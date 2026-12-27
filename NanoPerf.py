"""NanoPerf — Windows 轻量性能监控桌面组件（单文件版）.

依赖安装（Windows cmd，强制使用清华大学 PyPI 镜像）:
    python -m pip install PyQt6 psutil pywin32 wmi pyinstaller -i https://pypi.tuna.tsinghua.edu.cn/simple

源码运行:
    python NanoPerf.py

特性:
    * 顶部状态栏 / 置顶居中 / 可拖动列表卡片三种样式，位置独立记忆
    * 置顶居中样式位于屏幕顶部中央，宽度默认屏幕三分之一，可无级调节，
      最窄自动适配可见内容，UI 始终居中且不会超出窗口，并支持窗口置顶开关；
      顶部两角为直角，底部两角为圆角
    * 顶部状态栏与置顶居中栏使用固定宽度数值槽位，数值变化不推动其他项目；
      窗口宽度只在指标可见状态、进度条、屏幕或样式等布局结构变化时重算
    * CPU、内存、网络、CPU/GPU 温度、GPU/显存占用，可按项开关
    * 托盘常驻、动态 CPU 环形图标、完整 Tooltip、统一右键菜单
    * 浅色 / 深色 / 跟随系统主题；0%~100% 背景透明度实时预览
    * 鼠标点击穿透、窗口置顶、开机自启、JSON 配置持久化
    * 单画布自绘、低优先级采集线程、仅数值变化时重绘

说明:
    * 温度优先读取 Windows WMI；NVIDIA 驱动可用时使用 NVML，AMD 显卡驱动可用时
      使用 ADL（atiadlxx.dll）作为温度回退；Ryzen 桌面处理器若未通过 ACPI/WMI
      暴露温度，普通权限下无法访问内核级传感器时会自动隐藏 CPU 温度。
      GPU 利用率/显存计数器在本机 WMI 查询中单次耗时数秒，因此改用
      Windows 原生 PDH 计数器高频读取；读取失败或硬件不支持时自动隐藏。
    * 打包为单 EXE 后，配置文件自动生成在 EXE 同级目录。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import gc
import json
import math
import os
from pathlib import Path
import re
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple
import winreg

import psutil
from PyQt6.QtCore import (
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QAction,
    QActionGroup,
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QSlider,
    QSystemTrayIcon,
    QWidget,
    QWidgetAction,
)


APP_NAME = "NanoPerf"
APP_VERSION = "1.1.3"
CONFIG_FILENAME = "NanoPerf.json"

METRIC_ORDER: Tuple[str, ...] = (
    "cpu",
    "mem",
    "network",
    "cpu_temp",
    "gpu_temp",
    "gpu_usage",
    "vram",
)
METRIC_LABELS: Dict[str, str] = {
    "cpu": "CPU 占用",
    "mem": "内存占用",
    "network": "网络",
    "cpu_temp": "CPU 温度",
    "gpu_temp": "显卡温度",
    "gpu_usage": "显卡占用",
    "vram": "显存占用",
}
CORE_PLACEHOLDER_METRICS = frozenset(("cpu", "mem", "network"))
HARDWARE_VALUE_KEYS: Tuple[str, ...] = ("cpu_temp", "gpu_temp", "gpu_usage", "vram")

REFRESH_CHOICES: Tuple[int, ...] = (500, 1000, 2000, 3000, 5000)
REFRESH_LABELS: Dict[int, str] = {
    500: "0.5 秒",
    1000: "1 秒（推荐）",
    2000: "2 秒",
    3000: "3 秒",
    5000: "5 秒",
}

BAR_HEIGHT = 30
CARD_WIDTH = 272
CARD_PADDING_Y = 10.0
ICON_SIZE = 16.0
ICON_GAP = 5.0

CENTER_STYLE = "center"
DEFAULT_CENTER_WIDTH_PERCENT = 33
CENTER_WIDTH_MIN_PERCENT = 10
CENTER_ICON_GAP = 4.0
CENTER_ITEM_GAP = 10.0
CENTER_SIDE_PADDING = 10.0
CENTER_BAR_WIDTH = 32.0
EMPTY_HINT = "未选择监控指标 · 可在右键菜单开启"

# 顶部状态栏/置顶居中栏的固定数值槽位模板。槽位宽度按最宽的数字组合预留，
# 实时数值仅在槽位内变化，不再影响其他项目或窗口宽度。
VALUE_SLOT_TEMPLATES: Dict[str, str] = {
    "cpu": "888%",
    "mem": "888%",
    "network": "↑ 8888.88 MB/s  ↓ 8888.88 MB/s",
    "cpu_temp": "888°C",
    "gpu_temp": "888°C",
    "gpu_usage": "888%",
    "vram": "888%",
}

RUN_REGISTRY_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE_NAME = "NanoPerf"

DISPLAY_ADAPTER_CLASS_KEY = (
    r"SYSTEM\CurrentControlSet\Control\Class"
    r"\{4d36e968-e325-11ce-bfc1-08002be10318}"
)


# ---------------------------------------------------------------------------
# 配置与通用辅助函数
# ---------------------------------------------------------------------------


def application_directory() -> Path:
    """返回程序所在目录；PyInstaller onefile 下使用 EXE 所在目录，而非 _MEIPASS。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def default_metrics() -> Dict[str, bool]:
    return {key: True for key in METRIC_ORDER}


def default_config() -> Dict[str, Any]:
    return {
        "version": 1,
        "style": "bar",
        "theme": "system",
        "transparency": 18,
        "always_on_top": True,
        "click_through": False,
        "show_bars": True,
        "refresh_ms": 1000,
        "center_width_percent": DEFAULT_CENTER_WIDTH_PERCENT,
        "metrics": default_metrics(),
        "positions": {},
    }


def _strict_bool(value: Any, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _strict_int(value: Any, low: int, high: int, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(low, min(high, value))


def _sanitize_positions(raw: Any) -> Dict[str, Dict[str, Any]]:
    positions: Dict[str, Dict[str, Any]] = {}
    if not isinstance(raw, dict):
        return positions
    for style in ("bar", CENTER_STYLE, "card"):
        item = raw.get(style)
        if not isinstance(item, dict):
            continue
        x, y = item.get("x"), item.get("y")
        if (
            isinstance(x, bool)
            or isinstance(y, bool)
            or not isinstance(x, int)
            or not isinstance(y, int)
            or not (-100000 <= x <= 100000 and -100000 <= y <= 100000)
        ):
            continue
        entry: Dict[str, Any] = {"x": x, "y": y}
        if style in ("bar", CENTER_STYLE):
            screen = item.get("screen")
            if isinstance(screen, str) and 0 < len(screen) <= 256:
                entry["screen"] = screen
        positions[style] = entry
    return positions


def sanitize_config(raw: Any) -> Dict[str, Any]:
    """对用户可编辑的 JSON 做类型、范围和枚举值校验，异常字段回到默认值。"""
    config = default_config()
    if not isinstance(raw, dict):
        return config

    if raw.get("style") in ("bar", CENTER_STYLE, "card"):
        config["style"] = raw["style"]
    if raw.get("theme") in ("system", "light", "dark"):
        config["theme"] = raw["theme"]
    config["transparency"] = _strict_int(raw.get("transparency"), 0, 100, 18)
    config["always_on_top"] = _strict_bool(raw.get("always_on_top"), True)
    config["click_through"] = _strict_bool(raw.get("click_through"), False)
    config["show_bars"] = _strict_bool(raw.get("show_bars"), True)
    config["center_width_percent"] = _strict_int(
        raw.get("center_width_percent"),
        CENTER_WIDTH_MIN_PERCENT,
        100,
        DEFAULT_CENTER_WIDTH_PERCENT,
    )
    refresh = raw.get("refresh_ms")
    if isinstance(refresh, int) and not isinstance(refresh, bool) and refresh in REFRESH_CHOICES:
        config["refresh_ms"] = refresh

    metrics = raw.get("metrics")
    if isinstance(metrics, dict):
        for key in METRIC_ORDER:
            value = metrics.get(key)
            if isinstance(value, bool):
                config["metrics"][key] = value
    config["positions"] = _sanitize_positions(raw.get("positions"))
    return config


def load_config(path: Path) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return sanitize_config(json.load(handle))
    except (OSError, ValueError, TypeError):
        return default_config()


def save_config(path: Path, config: Dict[str, Any]) -> bool:
    """原子写入 JSON；目录不可写时尝试直接写入，绝不抛出异常影响退出。"""
    text = json.dumps(config, ensure_ascii=False, indent=2)
    temp_path = path.with_name(path.name + ".tmp")
    try:
        with open(temp_path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
        return True
    except OSError:
        try:
            temp_path.unlink()
        except OSError:
            pass
        try:
            with open(path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
                handle.write("\n")
            return True
        except OSError:
            return False


def format_rate(bytes_per_second: float) -> str:
    """网络速率格式化为 KB/s 或 MB/s，始终使用 1024 进制与一位/两位小数。"""
    rate = max(0.0, float(bytes_per_second))
    if rate >= 1024.0 * 1024.0:
        return f"{rate / (1024.0 * 1024.0):.2f} MB/s"
    return f"{rate / 1024.0:.1f} KB/s"


def autostart_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}"'
    interpreter = Path(sys.executable).resolve()
    pythonw = interpreter.with_name("pythonw.exe")
    if pythonw.exists():
        interpreter = pythonw
    return f'"{interpreter}" "{Path(__file__).resolve()}"'


def set_thread_below_normal() -> bool:
    """把当前采集线程降为 Below Normal，避免抢占 UI 和前台程序。"""
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentThread.restype = wintypes.HANDLE
        kernel32.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
        kernel32.SetThreadPriority.restype = wintypes.BOOL
        return bool(kernel32.SetThreadPriority(kernel32.GetCurrentThread(), -1))
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 配色与主题
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ThemePalette:
    name: str
    surface_top: str
    surface_bottom: str
    border: str
    border_alpha: int
    text: str
    muted: str
    bar_track: str
    bar_track_alpha: int
    icons: Dict[str, str]
    menu_bg: str
    menu_border: str
    menu_hover: str
    menu_sep: str
    accent: str


LIGHT_THEME = ThemePalette(
    name="light",
    surface_top="#f9fcff",
    surface_bottom="#eaf1f8",
    border="#9aabbf",
    border_alpha=120,
    text="#17212e",
    muted="#5d6c7e",
    bar_track="#64748b",
    bar_track_alpha=55,
    icons={
        "cpu": "#2563eb",
        "mem": "#059669",
        "network": "#0891b2",
        "cpu_temp": "#d97706",
        "gpu_temp": "#e11d48",
        "gpu_usage": "#7c3aed",
        "vram": "#db2777",
    },
    menu_bg="#fbfdff",
    menu_border="#c5d0de",
    menu_hover="#e5eef9",
    menu_sep="#dbe4ef",
    accent="#2563eb",
)

DARK_THEME = ThemePalette(
    name="dark",
    surface_top="#1c2737",
    surface_bottom="#111923",
    border="#ffffff",
    border_alpha=38,
    text="#eff5fc",
    muted="#a8b6c8",
    bar_track="#94a3b8",
    bar_track_alpha=70,
    icons={
        "cpu": "#60a5fa",
        "mem": "#34d399",
        "network": "#22d3ee",
        "cpu_temp": "#fbbf24",
        "gpu_temp": "#fb7185",
        "gpu_usage": "#a78bfa",
        "vram": "#f472b6",
    },
    menu_bg="#172231",
    menu_border="#35455a",
    menu_hover="#26374d",
    menu_sep="#2a3a4e",
    accent="#60a5fa",
)


def system_prefers_dark(app: QApplication) -> bool:
    try:
        scheme = QGuiApplication.styleHints().colorScheme()
        color_scheme = getattr(Qt, "ColorScheme", None)
        if color_scheme is not None:
            if scheme == color_scheme.Dark:
                return True
            if scheme == color_scheme.Light:
                return False
    except Exception:
        pass
    try:
        return app.palette().color(QPalette.ColorRole.Window).lightness() < 128
    except Exception:
        return False


def disable_ui_effects() -> None:
    """关闭菜单/托盘提示等 Qt 默认淡入淡出动画，降低瞬时绘制和等待开销。"""
    effect_enum = getattr(Qt, "UIEffect", None)
    if effect_enum is None:
        return
    for name in (
        "UI_General",
        "UI_AnimateMenu",
        "UI_FadeMenu",
        "UI_AnimateCombo",
        "UI_AnimateTooltip",
        "UI_FadeTooltip",
    ):
        effect = getattr(effect_enum, name, None)
        if effect is not None:
            try:
                QApplication.setEffectEnabled(effect, False)
            except Exception:
                pass


def draw_metric_icon(painter: QPainter, key: str, x: float, y: float, size: float, color: str) -> None:
    """以 16×16 逻辑网格绘制无外部资源的矢量图标。"""
    qcolor = QColor(color)
    painter.save()
    painter.translate(x, y)
    scale = size / 16.0
    painter.scale(scale, scale)
    pen = QPen(qcolor, 1.35)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    if key == "cpu":
        painter.drawRoundedRect(QRectF(3.6, 3.6, 8.8, 8.8), 1.8, 1.8)
        painter.drawRect(QRectF(6.3, 6.3, 3.4, 3.4))
        for offset in (5.6, 8.0, 10.4):
            painter.drawLine(QPointF(offset, 3.6), QPointF(offset, 1.7))
            painter.drawLine(QPointF(offset, 12.4), QPointF(offset, 14.3))
            painter.drawLine(QPointF(3.6, offset), QPointF(1.7, offset))
            painter.drawLine(QPointF(12.4, offset), QPointF(14.3, offset))
    elif key == "mem":
        painter.drawRoundedRect(QRectF(1.7, 4.1, 12.6, 7.8), 1.5, 1.5)
        for offset in (5.2, 8.0, 10.8):
            painter.drawLine(QPointF(offset, 6.4), QPointF(offset, 9.6))
        for offset in (4.2, 7.0, 9.8, 12.6):
            painter.drawLine(QPointF(offset, 11.9), QPointF(offset, 13.7))
    elif key == "network":
        painter.drawLine(QPointF(4.8, 12.1), QPointF(4.8, 4.2))
        painter.drawLine(QPointF(2.8, 6.3), QPointF(4.8, 4.2))
        painter.drawLine(QPointF(6.8, 6.3), QPointF(4.8, 4.2))
        painter.drawLine(QPointF(11.2, 3.9), QPointF(11.2, 11.8))
        painter.drawLine(QPointF(9.2, 9.7), QPointF(11.2, 11.8))
        painter.drawLine(QPointF(13.2, 9.7), QPointF(11.2, 11.8))
    elif key in ("cpu_temp", "gpu_temp"):
        painter.drawRoundedRect(QRectF(6.4, 2.0, 3.2, 8.8), 1.6, 1.6)
        painter.setBrush(qcolor)
        painter.drawEllipse(QRectF(5.4, 8.9, 5.2, 5.2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(QPointF(8.0, 4.2), QPointF(8.0, 10.2))
        if key == "cpu_temp":
            painter.drawLine(QPointF(10.6, 4.2), QPointF(12.0, 4.2))
            painter.drawLine(QPointF(10.6, 6.5), QPointF(11.6, 6.5))
        else:
            painter.drawLine(QPointF(2.5, 5.0), QPointF(4.1, 5.0))
            painter.drawLine(QPointF(2.5, 7.1), QPointF(3.6, 7.1))
    elif key == "gpu_usage":
        painter.drawRoundedRect(QRectF(1.4, 4.2, 13.2, 7.6), 1.6, 1.6)
        painter.drawEllipse(QRectF(4.3, 6.6, 2.8, 2.8))
        painter.drawEllipse(QRectF(8.9, 6.6, 2.8, 2.8))
        painter.drawLine(QPointF(4.0, 12.2), QPointF(4.0, 14.0))
        painter.drawLine(QPointF(12.0, 12.2), QPointF(12.0, 14.0))
    else:  # vram
        painter.drawRoundedRect(QRectF(2.1, 2.8, 11.8, 4.2), 1.1, 1.1)
        painter.drawRoundedRect(QRectF(2.1, 9.0, 11.8, 4.2), 1.1, 1.1)
        painter.drawLine(QPointF(4.8, 4.9), QPointF(11.2, 4.9))
        painter.drawLine(QPointF(4.8, 11.1), QPointF(11.2, 11.1))
    painter.restore()


def draw_progress_bar(
    painter: QPainter,
    rect: QRectF,
    percentage: float,
    accent: QColor,
    palette: ThemePalette,
) -> None:
    radius = rect.height() / 2.0
    track = QColor(palette.bar_track)
    track.setAlpha(palette.bar_track_alpha)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(track)
    painter.drawRoundedRect(rect, radius, radius)
    value = max(0.0, min(100.0, float(percentage)))
    if value > 0:
        width = max(rect.height(), rect.width() * value / 100.0)
        width = min(width, rect.width())
        fill = QColor(accent)
        fill.setAlpha(238)
        painter.setBrush(fill)
        painter.drawRoundedRect(QRectF(rect.x(), rect.y(), width, rect.height()), radius, radius)
    painter.setBrush(Qt.BrushStyle.NoBrush)


def make_tray_icon(cpu_percent: Optional[int]) -> QIcon:
    """动态托盘图标：圆环长度概览 CPU 占用，按负载分级变色。"""
    icon = QIcon()
    value = 0 if cpu_percent is None else max(0, min(100, int(cpu_percent)))
    if value < 60:
        ring_color = QColor("#38bdf8")
    elif value < 85:
        ring_color = QColor("#f59e0b")
    else:
        ring_color = QColor("#ef4444")
    for size in (16, 20, 24, 32, 48, 64):
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        stroke = max(1.8, size * 0.145)
        inset = stroke * 0.75 + size * 0.075
        rect = QRectF(inset, inset, size - 2.0 * inset, size - 2.0 * inset)
        pen = QPen(QColor(148, 163, 184, 125), stroke)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawArc(rect, 90 * 16, -360 * 16)
        if value > 0:
            pen.setColor(ring_color)
            painter.setPen(pen)
            painter.drawArc(rect, 90 * 16, int(-360 * 16 * value / 100.0))
        if size >= 24:
            dot_radius = max(1.0, size * 0.055)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(ring_color.red(), ring_color.green(), ring_color.blue(), 210))
            center = size / 2.0
            painter.drawEllipse(QRectF(center - dot_radius, center - dot_radius, 2 * dot_radius, 2 * dot_radius))
        painter.end()
        icon.addPixmap(pixmap)
    return icon


# ---------------------------------------------------------------------------
# Windows 硬件数据提供器
# ---------------------------------------------------------------------------


def read_total_vram_bytes() -> int:
    """从显示适配器类键读取专用显存总量（字节）；64 位值优先于 32 位回退值。"""
    total = 0
    access = winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, DISPLAY_ADAPTER_CLASS_KEY, 0, access) as root:
            index = 0
            while True:
                try:
                    sub_name = winreg.EnumKey(root, index)
                except OSError:
                    break
                index += 1
                if not re.fullmatch(r"\d{4}", sub_name):
                    continue
                size = 0
                try:
                    with winreg.OpenKey(root, sub_name, 0, winreg.KEY_READ) as adapter:
                        for value_name in ("HardwareInformation.qwMemorySize", "HardwareInformation.MemorySize"):
                            try:
                                value, _kind = winreg.QueryValueEx(adapter, value_name)
                            except OSError:
                                continue
                            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                                size = value
                                break
                            if isinstance(value, (bytes, bytearray)) and len(value) in (4, 8):
                                size = int.from_bytes(value, "little")
                                break
                        if size <= 0:
                            try:
                                adapter_ram, _kind = winreg.QueryValueEx(adapter, "AdapterRAM")
                                if isinstance(adapter_ram, int) and adapter_ram > 0:
                                    size = adapter_ram
                            except OSError:
                                pass
                except OSError:
                    continue
                if 0 < size < 1024**4:
                    total += size
    except OSError:
        return 0
    return total


class _PdhCounterValue(ctypes.Structure):
    _fields_ = [
        ("CStatus", wintypes.DWORD),
        ("doubleValue", ctypes.c_double),
    ]


class _PdhCounterValueItem(ctypes.Structure):
    _fields_ = [
        ("szName", wintypes.LPWSTR),
        ("FmtValue", _PdhCounterValue),
    ]


class GpuCounterProvider:
    """Windows 原生 PDH GPU Engine / Adapter Memory 计数器（毫秒级查询）。"""

    PDH_FMT_DOUBLE = 0x00000200
    PDH_MORE_DATA = 0x800007D2

    def __init__(self) -> None:
        self._pdh: Any = None
        self._query: Any = None
        self._usage_counter: Any = None
        self._memory_counter: Any = None
        self._setup()

    def _setup(self) -> None:
        try:
            pdh = ctypes.WinDLL("pdh", use_last_error=True)
            pdh.PdhOpenQueryW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
            pdh.PdhOpenQueryW.restype = ctypes.c_uint32
            pdh.PdhAddEnglishCounterW.argtypes = [
                ctypes.c_void_p,
                wintypes.LPCWSTR,
                ctypes.c_size_t,
                ctypes.POINTER(ctypes.c_void_p),
            ]
            pdh.PdhAddEnglishCounterW.restype = ctypes.c_uint32
            pdh.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
            pdh.PdhCollectQueryData.restype = ctypes.c_uint32
            pdh.PdhGetFormattedCounterArrayW.argtypes = [
                ctypes.c_void_p,
                wintypes.DWORD,
                ctypes.POINTER(wintypes.DWORD),
                ctypes.POINTER(wintypes.DWORD),
                ctypes.c_void_p,
            ]
            pdh.PdhGetFormattedCounterArrayW.restype = ctypes.c_uint32
            pdh.PdhCloseQuery.argtypes = [ctypes.c_void_p]
            pdh.PdhCloseQuery.restype = ctypes.c_uint32
        except Exception:
            self._pdh = None
            return

        self._pdh = pdh
        try:
            query = ctypes.c_void_p()
            if pdh.PdhOpenQueryW(None, None, ctypes.byref(query)) != 0:
                raise OSError("PdhOpenQueryW failed")
            self._query = query
            for attribute, path in (
                ("_usage_counter", r"\GPU Engine(*)\Utilization Percentage"),
                ("_memory_counter", r"\GPU Adapter Memory(*)\Dedicated Usage"),
            ):
                counter = ctypes.c_void_p()
                try:
                    status = pdh.PdhAddEnglishCounterW(query, path, 0, ctypes.byref(counter))
                except Exception:
                    status = 1
                if status == 0 and counter.value:
                    setattr(self, attribute, counter)
            if self._usage_counter is None and self._memory_counter is None:
                raise OSError("No GPU PDH counters available")
            # 首次 Collect 预热；调用方在首个 GPU 周期再读取，避免无效首值。
            pdh.PdhCollectQueryData(query)
        except Exception:
            self.close()

    def _collect_array(self, counter: Any) -> Optional[List[Tuple[str, float]]]:
        if self._pdh is None or self._query is None or counter is None:
            return None
        size = wintypes.DWORD(0)
        count = wintypes.DWORD(0)
        status = self._pdh.PdhGetFormattedCounterArrayW(
            counter, self.PDH_FMT_DOUBLE, ctypes.byref(size), ctypes.byref(count), None
        )
        if status == 0 and count.value == 0:
            return []
        if status != self.PDH_MORE_DATA or size.value == 0:
            return None
        buffer = ctypes.create_string_buffer(size.value)
        status = self._pdh.PdhGetFormattedCounterArrayW(
            counter,
            self.PDH_FMT_DOUBLE,
            ctypes.byref(size),
            ctypes.byref(count),
            ctypes.cast(buffer, ctypes.c_void_p),
        )
        if status != 0:
            return None
        try:
            items = ctypes.cast(buffer, ctypes.POINTER(_PdhCounterValueItem))
            results: List[Tuple[str, float]] = []
            for index in range(count.value):
                item = items[index]
                if item.FmtValue.CStatus in (0, 1) and item.szName:
                    results.append((str(item.szName), float(item.FmtValue.doubleValue)))
            return results
        except Exception:
            return None

    def read(self) -> Tuple[Optional[float], Optional[float]]:
        """返回 (GPU 利用率百分比, 专用显存已用字节数)；不可用字段为 None。"""
        if self._pdh is None or self._query is None:
            return None, None
        try:
            if self._pdh.PdhCollectQueryData(self._query) != 0:
                return None, None
        except Exception:
            return None, None

        usage: Optional[float] = None
        used_bytes: Optional[float] = None
        if self._usage_counter is not None:
            samples = self._collect_array(self._usage_counter)
            if samples is not None:
                if not samples:
                    usage = 0.0
                else:
                    groups: Dict[Tuple[str, str], float] = {}
                    for name, value in samples:
                        prefix, separator, engine_type = name.rpartition("_engtype_")
                        if not separator:
                            continue
                        match = re.search(r"(luid_.*?_phys_\d+)", prefix)
                        adapter = match.group(1) if match else "gpu"
                        key = (adapter, engine_type.lower())
                        groups[key] = groups.get(key, 0.0) + max(0.0, value)
                    if groups:
                        usage = min(100.0, max(groups.values()))
        if self._memory_counter is not None:
            samples = self._collect_array(self._memory_counter)
            if samples is not None:
                used_bytes = sum(max(0.0, value) for _name, value in samples)
        return usage, used_bytes

    def close(self) -> None:
        if self._pdh is not None and self._query is not None:
            try:
                self._pdh.PdhCloseQuery(self._query)
            except Exception:
                pass
        self._query = None
        self._usage_counter = None
        self._memory_counter = None
        self._pdh = None


class NvmlProvider:
    """可选 NVIDIA NVML 回退，仅使用显卡驱动自带 DLL，不新增 Python 依赖。"""

    def __init__(self) -> None:
        self._lib: Any = None
        self._handles: List[Any] = []
        self._get_temperature: Any = None
        self._get_utilization: Any = None
        self._get_memory: Any = None
        self._shutdown: Any = None
        try:
            candidates: List[str] = []
            system_root = os.environ.get("SystemRoot", r"C:\Windows")
            candidates.append(os.path.join(system_root, "System32", "nvml.dll"))
            program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
            candidates.append(os.path.join(program_files, "NVIDIA Corporation", "NVSMI", "nvml.dll"))
            lib = None
            for candidate in candidates:
                if os.path.isfile(candidate):
                    try:
                        lib = ctypes.WinDLL(candidate)
                        break
                    except OSError:
                        continue
            if lib is None:
                try:
                    lib = ctypes.WinDLL("nvml.dll")
                except OSError:
                    return
            init = getattr(lib, "nvmlInit_v2", None) or getattr(lib, "nvmlInit", None)
            get_count = getattr(lib, "nvmlDeviceGetCount_v2", None) or getattr(lib, "nvmlDeviceGetCount", None)
            get_handle = getattr(lib, "nvmlDeviceGetHandleByIndex_v2", None) or getattr(
                lib, "nvmlDeviceGetHandleByIndex", None
            )
            if init is None or get_count is None or get_handle is None:
                return
            if init() != 0:
                return
            self._lib = lib
            count = ctypes.c_uint(0)
            if get_count(ctypes.byref(count)) != 0:
                raise OSError("nvmlDeviceGetCount failed")
            for index in range(count.value):
                handle = ctypes.c_void_p()
                if get_handle(index, ctypes.byref(handle)) == 0 and handle.value:
                    self._handles.append(handle)
            if not self._handles:
                raise OSError("No NVML devices")
            self._get_temperature = getattr(lib, "nvmlDeviceGetTemperature", None)
            self._get_utilization = getattr(lib, "nvmlDeviceGetUtilizationRates", None)
            self._get_memory = getattr(lib, "nvmlDeviceGetMemoryInfo", None)
            self._shutdown = getattr(lib, "nvmlShutdown", None)
        except Exception:
            self._safe_shutdown()
            self._lib = None
            self._handles = []

    def _safe_shutdown(self) -> None:
        if self._shutdown is not None:
            try:
                self._shutdown()
            except Exception:
                pass
        self._shutdown = None

    def temperature(self) -> Optional[int]:
        if not self._handles or self._get_temperature is None:
            return None
        values: List[int] = []
        try:
            for handle in self._handles:
                value = ctypes.c_uint(0)
                if self._get_temperature(handle, 0, ctypes.byref(value)) == 0 and 0 < value.value < 135:
                    values.append(int(value.value))
        except Exception:
            return None
        return max(values) if values else None

    def read_all(self) -> Dict[str, Any]:
        """NVML 全量回退：GPU 利用率、显存百分比与温度。"""
        if not self._handles:
            return {}
        result: Dict[str, Any] = {}
        temperatures: List[int] = []
        utilizations: List[int] = []
        used_total = 0
        memory_total = 0
        try:
            class _Utilization(ctypes.Structure):
                _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]

            class _Memory(ctypes.Structure):
                _fields_ = [
                    ("total", ctypes.c_ulonglong),
                    ("free", ctypes.c_ulonglong),
                    ("used", ctypes.c_ulonglong),
                ]

            for handle in self._handles:
                if self._get_temperature is not None:
                    temp = ctypes.c_uint(0)
                    if self._get_temperature(handle, 0, ctypes.byref(temp)) == 0 and 0 < temp.value < 135:
                        temperatures.append(int(temp.value))
                if self._get_utilization is not None:
                    util = _Utilization()
                    if self._get_utilization(handle, ctypes.byref(util)) == 0:
                        utilizations.append(int(util.gpu))
                if self._get_memory is not None:
                    memory = _Memory()
                    if self._get_memory(handle, ctypes.byref(memory)) == 0 and memory.total > 0:
                        used_total += int(memory.used)
                        memory_total += int(memory.total)
        except Exception:
            return result
        if temperatures:
            # 使用 °C（U+00B0 + C）而非单字符 ℃：后者会让 Qt 加载较大的字体回退并显著增加内存。
            result["gpu_temp"] = f"{max(temperatures)}°C"
        if utilizations:
            result["gpu_usage"] = max(0, min(100, max(utilizations)))
        if memory_total > 0:
            result["vram"] = max(0, min(100, int(round(used_total * 100.0 / memory_total))))
        return result

    def close(self) -> None:
        self._safe_shutdown()
        self._get_temperature = None
        self._get_utilization = None
        self._get_memory = None
        self._handles = []
        self._lib = None


class _AdlSensor(ctypes.Structure):
    _fields_ = [("supported", ctypes.c_int), ("value", ctypes.c_int)]


class _AdlPMLogData(ctypes.Structure):
    _fields_ = [("size", ctypes.c_int), ("sensors", _AdlSensor * 256)]


class AdlProvider:
    """AMD 显卡驱动自带的 ADL 温度回退（atiadlxx.dll），普通用户权限即可读取。"""

    _ADL_OK = 0
    _PMLOG_MAX = 256
    _SENSOR_EDGE = 8
    _SENSOR_TEMP_GFX = 28
    _MAX_ADAPTERS = 32

    _PMLogData = _AdlPMLogData

    def __init__(self) -> None:
        self._lib: Any = None
        self._context: Any = None
        self._count_fn: Any = None
        self._pmlog_fn: Any = None
        self._destroy_fn: Any = None
        self._malloc_callback: Any = None
        self._allocations: List[Any] = []
        try:
            # 使用显卡驱动安装到 System32 的 ADL，不把厂商 DLL 打进 EXE。
            adl_path = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "atiadlxx.dll")
            lib = ctypes.WinDLL(adl_path)
            malloc_callback_type = ctypes.WINFUNCTYPE(ctypes.c_void_p, ctypes.c_int)

            def _adl_malloc(size: int) -> int:
                buffer = ctypes.create_string_buffer(max(1, int(size)))
                self._allocations.append(buffer)
                return ctypes.addressof(buffer)

            self._malloc_callback = malloc_callback_type(_adl_malloc)
            create = lib.ADL2_Main_Control_Create
            create.argtypes = [malloc_callback_type, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
            create.restype = ctypes.c_int
            context = ctypes.c_void_p()
            if create(self._malloc_callback, 1, ctypes.byref(context)) != self._ADL_OK or not context.value:
                raise OSError("ADL2_Main_Control_Create failed")

            self._lib = lib
            self._context = context
            count_fn = lib.ADL2_Adapter_NumberOfAdapters_Get
            count_fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
            count_fn.restype = ctypes.c_int
            pmlog_fn = lib.ADL2_New_QueryPMLogData_Get
            pmlog_fn.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(_AdlPMLogData)]
            pmlog_fn.restype = ctypes.c_int
            self._count_fn = count_fn
            self._pmlog_fn = pmlog_fn
            destroy = getattr(lib, "ADL2_Main_Control_Destroy", None)
            if destroy is not None:
                destroy.argtypes = [ctypes.c_void_p]
                destroy.restype = ctypes.c_int
                self._destroy_fn = destroy
        except Exception:
            self.close()

    def temperature(self) -> Optional[int]:
        """读取各 AMD 适配器的 GPU 边缘温度，取最高值；失败返回 None。"""
        if self._lib is None or self._context is None or self._count_fn is None or self._pmlog_fn is None:
            return None
        try:
            count = ctypes.c_int(0)
            if self._count_fn(self._context, ctypes.byref(count)) != self._ADL_OK or count.value <= 0:
                return None
            values: List[int] = []
            for index in range(min(count.value, self._MAX_ADAPTERS)):
                data = _AdlPMLogData()
                data.size = ctypes.sizeof(_AdlPMLogData)
                if self._pmlog_fn(self._context, index, ctypes.byref(data)) != self._ADL_OK:
                    continue
                for slot in (self._SENSOR_EDGE, self._SENSOR_TEMP_GFX):
                    sensor = data.sensors[slot]
                    if sensor.supported and 0 < sensor.value < 135:
                        values.append(int(sensor.value))
                        break
            return max(values) if values else None
        except Exception:
            return None

    def close(self) -> None:
        if self._lib is not None and self._context is not None and self._destroy_fn is not None:
            try:
                self._destroy_fn(self._context)
            except Exception:
                pass
        self._context = None
        self._count_fn = None
        self._pmlog_fn = None
        self._destroy_fn = None
        self._malloc_callback = None
        self._allocations = []
        self._lib = None


class HardwareProvider:
    """在单一硬件线程内管理 WMI、PDH、NVML、AMD ADL 的初始化、读取与永久降级。"""

    def __init__(self) -> None:
        self._pythoncom: Any = None
        self._wmi_module: Any = None
        self._com_initialized = False
        self._wmi = None
        self._cim = None
        self._root_wmi = None
        self._wmi_ready = False
        self._cpu_temp_supported = True
        self._gpu_temp_supported = True
        self._wmi_gpu_temp_state: Optional[bool] = None
        self._total_vram = read_total_vram_bytes()
        self._pdh_failures = 0
        self._nvml_checked = False
        self._nvml: Optional[NvmlProvider] = None
        self._adl_checked = False
        self._adl: Optional[AdlProvider] = None
        self._pdh: Optional[GpuCounterProvider] = None
        try:
            import pythoncom  # type: ignore
            import wmi as wmi_module  # type: ignore

            self._pythoncom = pythoncom
            self._wmi_module = wmi_module
        except Exception:
            self._pythoncom = None
            self._wmi_module = None
        try:
            self._pdh = GpuCounterProvider()
            if self._pdh._query is None and self._pdh._pdh is None:
                self._pdh = None
        except Exception:
            self._pdh = None

    def _ensure_com(self) -> bool:
        if self._pythoncom is None or self._wmi_module is None:
            return False
        if not self._com_initialized:
            try:
                self._pythoncom.CoInitialize()
                self._com_initialized = True
            except Exception:
                return False
        return True

    def _ensure_wmi(self) -> bool:
        if self._wmi_ready:
            return self._wmi is not None
        self._wmi_ready = True
        if not self._ensure_com():
            return False
        try:
            self._wmi = self._wmi_module.WMI()
        except Exception:
            self._wmi = None
        return self._wmi is not None

    def _get_cim(self) -> Any:
        if self._cim is None and self._ensure_wmi():
            self._cim = self._wmi
        return self._cim

    def _get_root_wmi(self) -> Any:
        if self._root_wmi is None and self._ensure_com() and self._wmi_module is not None:
            self._root_wmi = self._wmi_module.WMI(namespace=r"root\wmi")
        return self._root_wmi

    def _get_nvml(self) -> Optional[NvmlProvider]:
        if not self._nvml_checked:
            self._nvml_checked = True
            try:
                self._nvml = NvmlProvider()
                if self._nvml._lib is None:
                    self._nvml = None
            except Exception:
                self._nvml = None
        return self._nvml

    def _get_adl(self) -> Optional[AdlProvider]:
        if not self._adl_checked:
            self._adl_checked = True
            try:
                self._adl = AdlProvider()
                if self._adl._lib is None:
                    self._adl = None
            except Exception:
                self._adl = None
        return self._adl

    def _read_cpu_temperature(self) -> Optional[int]:
        candidates: List[float] = []
        try:
            root_wmi = self._get_root_wmi()
            if root_wmi is not None:
                for zone in root_wmi.MSAcpi_ThermalZoneTemperature():
                    try:
                        raw = float(zone.CurrentTemperature)
                    except Exception:
                        continue
                    celsius = raw / 10.0 - 273.15
                    if 5.0 <= celsius <= 125.0:
                        candidates.append(celsius)
        except Exception:
            pass
        if candidates:
            return int(round(max(candidates)))

        # 部分 Windows 版本通过性能计数器 ThermalZoneInformation 暴露温度。
        try:
            cim = self._get_cim()
            if cim is not None:
                for zone in cim.Win32_PerfFormattedData_Counters_ThermalZoneInformation():
                    for attr in ("Temperature", "HighPrecisionTemperature"):
                        try:
                            raw = float(getattr(zone, attr))
                        except Exception:
                            continue
                        for celsius in (raw - 273.15, raw / 10.0 - 273.15):
                            if 5.0 <= celsius <= 125.0:
                                candidates.append(celsius)
        except Exception:
            pass
        if candidates:
            return int(round(max(candidates)))
        return None

    def _read_wmi_gpu_temperature(self) -> Optional[int]:
        if self._wmi_gpu_temp_state is False:
            return None
        cim = self._get_cim()
        if cim is None:
            self._wmi_gpu_temp_state = False
            return None
        try:
            getter = getattr(
                cim,
                "Win32_PerfFormattedData_GPUPerformanceCounters_GPUTemperature",
                None,
            )
            if getter is None:
                self._wmi_gpu_temp_state = False
                return None
            values: List[float] = []
            for item in getter():
                for attr in ("Temperature", "CurrentTemperature"):
                    try:
                        raw = float(getattr(item, attr))
                    except Exception:
                        continue
                    for celsius in (raw, raw - 273.15, raw / 10.0 - 273.15):
                        if 5.0 <= celsius <= 125.0:
                            values.append(celsius)
                            break
            self._wmi_gpu_temp_state = bool(values)
            if values:
                return int(round(max(values)))
        except Exception:
            self._wmi_gpu_temp_state = False
        return None

    def read_temperatures(self) -> Dict[str, Optional[str]]:
        """只返回可读温度；首次失败即永久禁用对应来源，避免反复无效查询。"""
        result: Dict[str, Optional[str]] = {}
        if self._cpu_temp_supported:
            try:
                value = self._read_cpu_temperature()
            except Exception:
                value = None
            if value is None:
                self._cpu_temp_supported = False
                result["cpu_temp"] = None
            else:
                result["cpu_temp"] = f"{value}°C"

        if self._gpu_temp_supported:
            try:
                value = self._read_wmi_gpu_temperature()
                if value is None:
                    nvml = self._get_nvml()
                    if nvml is not None:
                        value = nvml.temperature()
                if value is None:
                    adl = self._get_adl()
                    if adl is not None:
                        value = adl.temperature()
            except Exception:
                value = None
            if value is None:
                self._gpu_temp_supported = False
                result["gpu_temp"] = None
            else:
                result["gpu_temp"] = f"{value}°C"
        return result

    def read_gpu_counters(self) -> Dict[str, int]:
        result: Dict[str, int] = {}
        if self._pdh is not None:
            try:
                usage, used_bytes = self._pdh.read()
            except Exception:
                usage, used_bytes = None, None
            if usage is not None or used_bytes is not None:
                self._pdh_failures = 0
                if usage is not None:
                    result["gpu_usage"] = max(0, min(100, int(round(usage))))
                if used_bytes is not None and self._total_vram > 0:
                    percent = used_bytes * 100.0 / float(self._total_vram)
                    result["vram"] = max(0, min(100, int(round(percent))))
            else:
                self._pdh_failures += 1
                if self._pdh_failures >= 3:
                    self._pdh.close()
                    self._pdh = None

        if self._pdh is None:
            nvml = self._get_nvml()
            if nvml is not None:
                nvml_values = nvml.read_all()
                for key in ("gpu_usage", "vram"):
                    if key not in result and key in nvml_values:
                        result[key] = int(nvml_values[key])
        return result

    def close(self) -> None:
        if self._pdh is not None:
            self._pdh.close()
            self._pdh = None
        if self._nvml is not None:
            self._nvml.close()
            self._nvml = None
        if self._adl is not None:
            self._adl.close()
            self._adl = None
        self._cim = None
        self._wmi = None
        self._root_wmi = None
        gc.collect()
        if self._com_initialized and self._pythoncom is not None:
            try:
                self._pythoncom.CoUninitialize()
            except Exception:
                pass
        self._com_initialized = False


# ---------------------------------------------------------------------------
# 后台采集线程与 Qt 信号桥
# ---------------------------------------------------------------------------


class TelemetryBridge(QObject):
    basic = pyqtSignal(dict)
    hardware = pyqtSignal(dict)


class BasicSampler(threading.Thread):
    """1 秒基础采样：CPU、内存、网络累计字节差分；只发送实际变化的字段。"""

    def __init__(
        self,
        bridge: TelemetryBridge,
        stop_event: threading.Event,
        wake_event: threading.Event,
        interval_getter: Callable[[], float],
    ) -> None:
        super().__init__(name="NanoPerf-BasicSampler", daemon=True)
        self._bridge = bridge
        self._stop = stop_event
        self._wake = wake_event
        self._interval = interval_getter

    def run(self) -> None:
        set_thread_below_normal()
        try:
            self._run_loop()
        except Exception:
            # 采集线程静默降级，UI 与托盘继续工作。
            return

    def _run_loop(self) -> None:
        interval = max(0.5, float(self._interval()))
        last_io = None
        last_time = time.monotonic()
        try:
            psutil.cpu_percent(interval=None)
        except Exception:
            pass
        try:
            last_io = psutil.net_io_counters()
        except Exception:
            last_io = None

        # 短预热使 CPU 与网络速率在首次显示时就是有效值。
        if self._stop.wait(min(0.35, interval)):
            return
        last_emitted: Optional[Dict[str, Any]] = None

        while not self._stop.is_set():
            now = time.monotonic()
            payload: Dict[str, Any] = {}
            try:
                cpu_value = psutil.cpu_percent(interval=None)
                payload["cpu"] = max(0, min(100, int(round(cpu_value))))
            except Exception:
                pass
            try:
                memory_value = psutil.virtual_memory().percent
                payload["mem"] = max(0, min(100, int(round(memory_value))))
            except Exception:
                pass
            try:
                io = psutil.net_io_counters()
            except Exception:
                io = None
            if io is not None and last_io is not None and now > last_time:
                elapsed = now - last_time
                sent = max(0, int(io.bytes_sent) - int(last_io.bytes_sent))
                received = max(0, int(io.bytes_recv) - int(last_io.bytes_recv))
                payload["net_up"] = format_rate(sent / elapsed)
                payload["net_down"] = format_rate(received / elapsed)
            if io is not None:
                last_io = io
                last_time = now

            changed = bool(payload) and (
                last_emitted is None or any(last_emitted.get(key) != value for key, value in payload.items())
            )
            if changed:
                last_emitted = dict(payload)
                try:
                    self._bridge.basic.emit(payload)
                except RuntimeError:
                    return

            interval = max(0.5, float(self._interval()))
            if self._wake.wait(interval):
                self._wake.clear()


class HardwareSampler(threading.Thread):
    """低优先级硬件线程：温度约 3 秒、GPU 计数器 1 秒；全部失败自动隐藏。"""

    def __init__(
        self,
        bridge: TelemetryBridge,
        stop_event: threading.Event,
        wake_event: threading.Event,
        interval_getter: Callable[[], float],
    ) -> None:
        super().__init__(name="NanoPerf-HardwareSampler", daemon=True)
        self._bridge = bridge
        self._stop = stop_event
        self._wake = wake_event
        self._interval = interval_getter

    def run(self) -> None:
        set_thread_below_normal()
        provider: Optional[HardwareProvider] = None
        try:
            provider = HardwareProvider()
            self._run_loop(provider)
        except Exception:
            return
        finally:
            if provider is not None:
                try:
                    provider.close()
                except Exception:
                    pass

    def _run_loop(self, provider: HardwareProvider) -> None:
        state: Dict[str, Any] = {key: None for key in HARDWARE_VALUE_KEYS}
        last_emitted: Optional[Dict[str, Any]] = None
        now = time.monotonic()
        next_gpu = now + 1.0  # 留出 PDH 首轮采样预热时间
        next_temp = now
        base_interval = max(0.5, float(self._interval()))
        gpu_interval = max(1.0, base_interval)
        temp_interval = max(3.0, base_interval * 3.0)

        while not self._stop.is_set():
            now = time.monotonic()
            changed = False

            if now >= next_temp:
                try:
                    temp_result = provider.read_temperatures()
                except Exception:
                    temp_result = {}
                for key in ("cpu_temp", "gpu_temp"):
                    if key in temp_result and state.get(key) != temp_result[key]:
                        state[key] = temp_result[key]
                        changed = True
                next_temp = now + temp_interval

            if now >= next_gpu:
                try:
                    gpu_result = provider.read_gpu_counters()
                except Exception:
                    gpu_result = {}
                for key in ("gpu_usage", "vram"):
                    if key in gpu_result and state.get(key) != gpu_result[key]:
                        state[key] = gpu_result[key]
                        changed = True
                next_gpu = now + gpu_interval

            if changed and state != last_emitted:
                last_emitted = dict(state)
                try:
                    self._bridge.hardware.emit(dict(state))
                except RuntimeError:
                    return

            base_interval = max(0.5, float(self._interval()))
            new_gpu_interval = max(1.0, base_interval)
            new_temp_interval = max(3.0, base_interval * 3.0)
            if new_gpu_interval != gpu_interval:
                gpu_interval = new_gpu_interval
                next_gpu = min(next_gpu, time.monotonic() + gpu_interval)
            if new_temp_interval != temp_interval:
                temp_interval = new_temp_interval
                next_temp = min(next_temp, time.monotonic() + temp_interval)

            wait_seconds = max(0.05, min(next_gpu, next_temp) - time.monotonic())
            if self._wake.wait(wait_seconds):
                self._wake.clear()


# ---------------------------------------------------------------------------
# 主窗口：背景、监控内容、菜单、托盘与设置
# ---------------------------------------------------------------------------


class NanoPerfWindow(QWidget):
    def __init__(self, app: QApplication, config_dir: Optional[Path] = None) -> None:
        super().__init__()
        self._app = app
        self._config_dir = Path(config_dir) if config_dir is not None else application_directory()
        self._config_path = self._config_dir / CONFIG_FILENAME
        config = load_config(self._config_path)

        self._style: str = config["style"]
        self._theme: str = config["theme"]
        self._transparency: int = int(config["transparency"])
        self._always_on_top: bool = bool(config["always_on_top"])
        self._click_through: bool = bool(config["click_through"])
        self._show_bars: bool = bool(config["show_bars"])
        self._refresh_ms: int = int(config["refresh_ms"])
        self._center_width_percent: int = int(config["center_width_percent"])
        self._metrics: Dict[str, bool] = dict(config["metrics"])
        self._positions: Dict[str, Dict[str, Any]] = dict(config["positions"])

        self._values: Dict[str, Any] = {key: None for key in ("cpu", "mem", "net_up", "net_down") + HARDWARE_VALUE_KEYS}
        self._applying_geometry = False
        self._dragging = False
        self._drag_offset = QPoint()
        self._watched_screens: set[int] = set()
        self._screen_refresh_pending = False
        self._shutdown_done = False
        self._last_icon_cpu: Any = object()
        self._last_tray_tooltip = ""
        self._last_window_tooltip = ""

        self._stop_event = threading.Event()
        self._basic_wake = threading.Event()
        self._hardware_wake = threading.Event()
        self._bridge: Optional[TelemetryBridge] = None
        self._workers: List[threading.Thread] = []

        self.setWindowFlags(self._window_flags())
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAutoFillBackground(False)
        self.setAccessibleName("NanoPerf 性能监控")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._build_fonts()
        self._palette = DARK_THEME if self._resolve_dark() else LIGHT_THEME
        self._build_menu()
        self._init_tray()
        self._connect_theme_and_screens()
        self._apply_theme(force=True)
        self._apply_style_geometry()
        self._sync_center_width_controls()

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(700)
        self._save_timer.timeout.connect(self._save_config_now)

        if not self._config_path.exists():
            self._save_config_now()
        self._refresh_view(force=True)

    # ---------- 初始化辅助 ----------

    def _build_fonts(self) -> None:
        self._font_name = QFont("Segoe UI")
        self._font_name.setPixelSize(12)
        self._font_value = QFont("Segoe UI")
        self._font_value.setPixelSize(13)
        self._font_value.setWeight(QFont.Weight.DemiBold)
        self._font_value_small = QFont("Segoe UI")
        self._font_value_small.setPixelSize(12)
        self._font_value_small.setWeight(QFont.Weight.DemiBold)
        self._font_compact = QFont("Segoe UI")
        self._font_compact.setPixelSize(12)
        self._font_compact.setWeight(QFont.Weight.DemiBold)
        self._font_hint = QFont("Segoe UI")
        self._font_hint.setPixelSize(12)

    def _window_flags(self) -> Qt.WindowType:
        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        if self._always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        if self._click_through:
            flags |= Qt.WindowType.WindowTransparentForInput
        return flags

    def _connect_theme_and_screens(self) -> None:
        hints = QGuiApplication.styleHints()
        signal = getattr(hints, "colorSchemeChanged", None)
        if signal is not None:
            try:
                signal.connect(self._on_color_scheme_changed)
            except Exception:
                pass
        try:
            self._app.screenAdded.connect(self._on_screen_added)
            self._app.screenRemoved.connect(self._on_screen_changed)
            self._app.primaryScreenChanged.connect(self._on_screen_changed)
        except Exception:
            pass
        for screen in QGuiApplication.screens():
            self._watch_screen(screen)

    def _watch_screen(self, screen: Any) -> None:
        if screen is None:
            return
        key = id(screen)
        if key in self._watched_screens:
            return
        self._watched_screens.add(key)
        for signal_name in ("availableGeometryChanged", "geometryChanged", "logicalDotsPerInchChanged"):
            signal = getattr(screen, signal_name, None)
            if signal is not None:
                try:
                    signal.connect(self._on_screen_changed)
                except Exception:
                    pass

    def _on_screen_added(self, screen: Any) -> None:
        self._watch_screen(screen)
        self._on_screen_changed()

    def _on_screen_changed(self, *_args: Any) -> None:
        if self._shutdown_done or self._screen_refresh_pending:
            return
        self._screen_refresh_pending = True
        QTimer.singleShot(0, self._refresh_geometry_after_screen_change)

    def _refresh_geometry_after_screen_change(self) -> None:
        self._screen_refresh_pending = False
        if self._shutdown_done:
            return
        self._applying_geometry = True
        try:
            if self._style == "bar":
                self._place_bar()
            elif self._style == CENTER_STYLE:
                old_percent = self._center_width_percent
                self._update_center_geometry_if_needed(force=True)
                self._sync_center_width_controls()
                if old_percent != self._center_width_percent:
                    self._schedule_save()
            else:
                self._clamp_current_card()
        except Exception:
            pass
        finally:
            self._applying_geometry = False
        self.update()

    # ---------- 菜单 ----------

    def _build_menu(self) -> None:
        disable_ui_effects()
        self._menu = QMenu(self)
        # 置顶的监控条可能盖住普通弹出菜单，菜单自身也置顶以保证右键菜单始终可见。
        self._menu.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self._menu.aboutToShow.connect(self._sync_menu)

        self._act_visible = QAction("显示桌面组件", self._menu)
        self._act_visible.setCheckable(True)
        self._act_visible.triggered.connect(self._on_visible_action)
        self._menu.addAction(self._act_visible)
        self._menu.addSeparator()

        style_menu = self._menu.addMenu("显示样式")
        self._style_group = QActionGroup(self._menu)
        self._style_group.setExclusive(True)
        self._style_actions: Dict[str, QAction] = {}
        for style, label in (("bar", "顶部状态栏"), (CENTER_STYLE, "置顶居中"), ("card", "列表卡片")):
            action = QAction(label, self._menu)
            action.setCheckable(True)
            action.setData(style)
            self._style_group.addAction(action)
            style_menu.addAction(action)
            action.triggered.connect(lambda _checked=False, s=style: self._set_style(s))
            self._style_actions[style] = action

        width_row = QWidget(self._menu)
        width_row.setObjectName("widthRow")
        width_layout = QHBoxLayout(width_row)
        width_layout.setContentsMargins(14, 5, 12, 5)
        width_layout.setSpacing(7)
        width_label = QLabel("居中栏宽度", width_row)
        width_label.setObjectName("widthLabel")
        self._width_slider = QSlider(Qt.Orientation.Horizontal, width_row)
        self._width_slider.setObjectName("widthSlider")
        self._width_slider.setRange(CENTER_WIDTH_MIN_PERCENT, 100)
        self._width_slider.setSingleStep(1)
        self._width_slider.setPageStep(5)
        self._width_slider.setFixedWidth(100)
        self._width_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._width_slider.valueChanged.connect(self._on_width_slider)
        self._width_value = QLabel(f"{self._center_width_percent}%", width_row)
        self._width_value.setObjectName("widthValue")
        self._width_value.setFixedWidth(34)
        self._width_value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        width_layout.addWidget(width_label)
        width_layout.addStretch(1)
        width_layout.addWidget(self._width_slider)
        width_layout.addWidget(self._width_value)
        width_action = QWidgetAction(self._menu)
        width_action.setDefaultWidget(width_row)
        self._menu.addAction(width_action)
        self._width_row = width_row

        metrics_menu = self._menu.addMenu("监控指标")
        self._metric_actions: Dict[str, QAction] = {}
        for key in METRIC_ORDER:
            action = QAction(METRIC_LABELS[key], self._menu)
            action.setCheckable(True)
            metrics_menu.addAction(action)
            action.triggered.connect(lambda checked=False, k=key: self._set_metric(k, bool(checked)))
            self._metric_actions[key] = action
        metrics_menu.addSeparator()
        self._act_bars = QAction("显示迷你进度条", self._menu)
        self._act_bars.setCheckable(True)
        self._act_bars.triggered.connect(self._set_show_bars)
        metrics_menu.addAction(self._act_bars)

        theme_menu = self._menu.addMenu("主题")
        self._theme_group = QActionGroup(self._menu)
        self._theme_group.setExclusive(True)
        self._theme_actions: Dict[str, QAction] = {}
        for theme, label in (("light", "浅色模式"), ("dark", "深色模式"), ("system", "跟随系统")):
            action = QAction(label, self._menu)
            action.setCheckable(True)
            action.setData(theme)
            self._theme_group.addAction(action)
            theme_menu.addAction(action)
            action.triggered.connect(lambda _checked=False, t=theme: self._set_theme(t))
            self._theme_actions[theme] = action

        refresh_menu = self._menu.addMenu("刷新频率")
        self._refresh_group = QActionGroup(self._menu)
        self._refresh_group.setExclusive(True)
        self._refresh_actions: Dict[int, QAction] = {}
        for milliseconds in REFRESH_CHOICES:
            action = QAction(REFRESH_LABELS[milliseconds], self._menu)
            action.setCheckable(True)
            action.setData(milliseconds)
            self._refresh_group.addAction(action)
            refresh_menu.addAction(action)
            action.triggered.connect(lambda _checked=False, ms=milliseconds: self._set_refresh(ms))
            self._refresh_actions[milliseconds] = action

        transparency_row = QWidget(self._menu)
        transparency_row.setObjectName("transparencyRow")
        row_layout = QHBoxLayout(transparency_row)
        row_layout.setContentsMargins(14, 5, 12, 5)
        row_layout.setSpacing(7)
        transparency_label = QLabel("背景透明度", transparency_row)
        transparency_label.setObjectName("transparencyLabel")
        self._transparency_slider = QSlider(Qt.Orientation.Horizontal, transparency_row)
        self._transparency_slider.setObjectName("transparencySlider")
        self._transparency_slider.setRange(0, 100)
        self._transparency_slider.setSingleStep(1)
        self._transparency_slider.setPageStep(5)
        self._transparency_slider.setFixedWidth(106)
        self._transparency_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._transparency_slider.valueChanged.connect(self._on_transparency_slider)
        self._transparency_value = QLabel("18%", transparency_row)
        self._transparency_value.setObjectName("transparencyValue")
        self._transparency_value.setFixedWidth(34)
        self._transparency_value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row_layout.addWidget(transparency_label)
        row_layout.addStretch(1)
        row_layout.addWidget(self._transparency_slider)
        row_layout.addWidget(self._transparency_value)
        transparency_action = QWidgetAction(self._menu)
        transparency_action.setDefaultWidget(transparency_row)
        self._menu.addAction(transparency_action)
        self._menu.addSeparator()

        self._act_click = QAction("鼠标点击穿透", self._menu)
        self._act_click.setCheckable(True)
        self._act_click.triggered.connect(self._set_click_through)
        self._menu.addAction(self._act_click)

        self._act_top = QAction("窗口置顶", self._menu)
        self._act_top.setCheckable(True)
        self._act_top.triggered.connect(self._set_always_on_top)
        self._menu.addAction(self._act_top)

        self._act_autostart = QAction("开机自启", self._menu)
        self._act_autostart.setCheckable(True)
        self._act_autostart.triggered.connect(self._set_autostart)
        self._menu.addAction(self._act_autostart)

        self._menu.addSeparator()
        exit_action = QAction("退出 NanoPerf", self._menu)
        exit_action.triggered.connect(self._quit)
        self._menu.addAction(exit_action)
        self._sync_menu()

    @staticmethod
    def _set_action_silently(action: QAction, checked: bool) -> None:
        previous = action.blockSignals(True)
        action.setChecked(checked)
        action.blockSignals(previous)

    def _sync_menu(self) -> None:
        self._set_action_silently(self._act_visible, self.isVisible())
        for style, action in self._style_actions.items():
            self._set_action_silently(action, style == self._style)
        for key, action in self._metric_actions.items():
            self._set_action_silently(action, bool(self._metrics.get(key)))
        self._set_action_silently(self._act_bars, self._show_bars)
        for theme, action in self._theme_actions.items():
            self._set_action_silently(action, theme == self._theme)
        for milliseconds, action in self._refresh_actions.items():
            self._set_action_silently(action, milliseconds == self._refresh_ms)
        previous = self._transparency_slider.blockSignals(True)
        self._transparency_slider.setValue(self._transparency)
        self._transparency_slider.blockSignals(previous)
        self._transparency_value.setText(f"{self._transparency}%")
        self._sync_center_width_controls()
        self._set_action_silently(self._act_click, self._click_through)
        self._set_action_silently(self._act_top, self._always_on_top)
        self._set_action_silently(self._act_autostart, self._is_autostart_enabled())

    # ---------- 托盘 ----------

    def _init_tray(self) -> None:
        self._tray: Optional[QSystemTrayIcon] = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(make_tray_icon(None), self)
        tray.setToolTip("NanoPerf · 正在采集…")
        tray.setContextMenu(self._menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self._tray = tray
        self._last_icon_cpu = "unset"

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self._set_widget_visible(not self.isVisible())

    def _on_visible_action(self, checked: bool) -> None:
        self._set_widget_visible(bool(checked))

    def _set_widget_visible(self, visible: bool) -> None:
        if not visible and self._tray is None:
            self._sync_menu()
            return
        if visible:
            self._apply_style_geometry()
            self.show()
        else:
            self.hide()
        self._sync_menu()

    # ---------- 主题 ----------

    def _resolve_dark(self) -> bool:
        if self._theme == "dark":
            return True
        if self._theme == "light":
            return False
        return system_prefers_dark(self._app)

    def _menu_stylesheet(self, palette: ThemePalette) -> str:
        return f"""
        QMenu {{
            background-color: {palette.menu_bg};
            color: {palette.text};
            border: 1px solid {palette.menu_border};
            padding: 5px 0px;
        }}
        QMenu::item {{
            padding: 6px 28px 6px 14px;
            background: transparent;
        }}
        QMenu::item:selected {{
            background-color: {palette.menu_hover};
        }}
        QMenu::item:disabled {{
            color: {palette.muted};
        }}
        QMenu::separator {{
            height: 1px;
            background: {palette.menu_sep};
            margin: 5px 10px;
        }}
        QMenu::indicator {{
            width: 14px;
            height: 14px;
            left: 8px;
        }}
        QWidget#transparencyRow, QWidget#widthRow {{
            background: transparent;
        }}
        QLabel#transparencyLabel, QLabel#transparencyValue,
        QLabel#widthLabel, QLabel#widthValue {{
            color: {palette.text};
            background: transparent;
            font-family: "Segoe UI";
            font-size: 12px;
        }}
        QLabel#widthLabel:disabled, QLabel#widthValue:disabled {{
            color: {palette.muted};
        }}
        QSlider#transparencySlider::groove:horizontal,
        QSlider#widthSlider::groove:horizontal {{
            height: 4px;
            background: {palette.menu_sep};
            border-radius: 2px;
        }}
        QSlider#transparencySlider::sub-page:horizontal,
        QSlider#widthSlider::sub-page:horizontal {{
            background: {palette.accent};
            border-radius: 2px;
        }}
        QSlider#transparencySlider::handle:horizontal,
        QSlider#widthSlider::handle:horizontal {{
            width: 12px;
            height: 12px;
            margin: -4px 0px;
            border-radius: 6px;
            background: {palette.accent};
        }}
        QSlider#widthSlider::handle:horizontal:disabled {{
            background: {palette.muted};
        }}
        QSlider#widthSlider::sub-page:horizontal:disabled {{
            background: {palette.muted};
        }}
        """

    def _apply_menu_theme(self) -> None:
        self._menu.setStyleSheet(self._menu_stylesheet(self._palette))
        palette = self._menu.palette()
        roles = (
            (QPalette.ColorRole.Window, self._palette.menu_bg),
            (QPalette.ColorRole.WindowText, self._palette.text),
            (QPalette.ColorRole.Base, self._palette.menu_bg),
            (QPalette.ColorRole.Text, self._palette.text),
            (QPalette.ColorRole.Button, self._palette.menu_bg),
            (QPalette.ColorRole.ButtonText, self._palette.text),
            (QPalette.ColorRole.Highlight, self._palette.menu_hover),
            (QPalette.ColorRole.HighlightedText, self._palette.text),
            (QPalette.ColorRole.ToolTipBase, self._palette.menu_bg),
            (QPalette.ColorRole.ToolTipText, self._palette.text),
        )
        for role, color in roles:
            palette.setColor(role, QColor(color))
        self._menu.setPalette(palette)

    def _apply_theme(self, force: bool = False) -> None:
        new_palette = DARK_THEME if self._resolve_dark() else LIGHT_THEME
        if not force and new_palette is self._palette:
            return
        self._palette = new_palette
        self._apply_menu_theme()
        self._menu.update()
        self.update()

    def _on_color_scheme_changed(self, *_args: Any) -> None:
        if self._theme == "system":
            self._apply_theme()

    # ---------- 设置动作 ----------

    def _set_theme(self, theme: str) -> None:
        if theme not in ("light", "dark", "system") or theme == self._theme:
            self._sync_menu()
            return
        self._theme = theme
        self._apply_theme(force=True)
        self._sync_menu()
        self._schedule_save()

    def _set_metric(self, key: str, enabled: bool) -> None:
        if key not in self._metrics or self._metrics[key] == enabled:
            self._sync_menu()
            return
        self._metrics[key] = enabled
        if self._style == CENTER_STYLE:
            self._update_center_geometry_if_needed(force=True)
            self._sync_center_width_controls()
        else:
            self._update_card_size_if_needed()
        self._refresh_view(force=True)
        self._sync_menu()
        self._schedule_save()

    def _set_show_bars(self, checked: bool) -> None:
        enabled = bool(checked)
        if enabled == self._show_bars:
            self._sync_menu()
            return
        self._show_bars = enabled
        if self._style == CENTER_STYLE:
            self._update_center_geometry_if_needed(force=True)
            self._sync_center_width_controls()
        else:
            self._update_card_size_if_needed()
        self.update()
        self._sync_menu()
        self._schedule_save()

    def _sync_center_width_controls(self) -> None:
        if not hasattr(self, "_width_slider"):
            return
        enabled = self._style == CENTER_STYLE
        self._width_row.setEnabled(enabled)
        minimum = self._center_min_percent()
        effective = min(100, max(minimum, self._center_width_percent))
        previous = self._width_slider.blockSignals(True)
        self._width_slider.setRange(minimum, 100)
        self._width_slider.setValue(effective)
        self._width_slider.blockSignals(previous)
        self._width_value.setText(f"{effective}%")

    def _on_width_slider(self, value: int) -> None:
        if self._style != CENTER_STYLE:
            return
        value = max(self._center_min_percent(), min(100, int(value)))
        if value == self._center_width_percent:
            self._width_value.setText(f"{value}%")
            self._sync_center_width_controls()
            return
        self._center_width_percent = value
        self._width_value.setText(f"{value}%")
        self._update_center_geometry_if_needed(force=True)
        self._sync_center_width_controls()
        self._schedule_save()

    def _on_transparency_slider(self, value: int) -> None:
        self._transparency_value.setText(f"{value}%")
        if value == self._transparency:
            return
        self._transparency = max(0, min(100, int(value)))
        self.update()
        self._schedule_save()

    def _set_refresh(self, milliseconds: int) -> None:
        if milliseconds not in REFRESH_CHOICES or milliseconds == self._refresh_ms:
            self._sync_menu()
            return
        self._refresh_ms = milliseconds
        self._basic_wake.set()
        self._hardware_wake.set()
        self._sync_menu()
        self._schedule_save()

    def _set_click_through(self, checked: bool) -> None:
        enabled = bool(checked)
        if enabled == self._click_through:
            self._sync_menu()
            return
        self._click_through = enabled
        self._reapply_window_flags()
        self._sync_menu()
        self._schedule_save()

    def _set_always_on_top(self, checked: bool) -> None:
        enabled = bool(checked)
        if enabled == self._always_on_top:
            self._sync_menu()
            return
        self._always_on_top = enabled
        self._reapply_window_flags()
        self._sync_menu()
        self._schedule_save()

    def _is_autostart_enabled(self) -> bool:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REGISTRY_KEY, 0, winreg.KEY_READ) as key:
                value, _kind = winreg.QueryValueEx(key, AUTOSTART_VALUE_NAME)
            return isinstance(value, str) and value.strip().casefold() == autostart_command().casefold()
        except OSError:
            return False

    def _set_autostart(self, checked: bool) -> None:
        enabled = bool(checked)
        success = False
        error_text = ""
        try:
            if enabled:
                with winreg.CreateKeyEx(
                    winreg.HKEY_CURRENT_USER, RUN_REGISTRY_KEY, 0, winreg.KEY_SET_VALUE
                ) as key:
                    winreg.SetValueEx(key, AUTOSTART_VALUE_NAME, 0, winreg.REG_SZ, autostart_command())
            else:
                try:
                    with winreg.OpenKey(
                        winreg.HKEY_CURRENT_USER, RUN_REGISTRY_KEY, 0, winreg.KEY_SET_VALUE
                    ) as key:
                        winreg.DeleteValue(key, AUTOSTART_VALUE_NAME)
                except FileNotFoundError:
                    pass
            success = self._is_autostart_enabled() == enabled
        except OSError as exc:
            error_text = str(exc)
        if not success:
            QMessageBox.warning(
                self,
                "NanoPerf",
                "无法更新开机自启设置。\n\n"
                "请确认当前用户对注册表 HKCU 的 Run 项有写入权限，"
                "或尝试将程序放在可写目录后重试。"
                + (f"\n\n系统信息：{error_text}" if error_text else ""),
            )
        self._sync_menu()

    # ---------- 几何与窗口标志 ----------

    def _primary_screen(self) -> Any:
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            return screen
        screens = QGuiApplication.screens()
        return screens[0] if screens else None

    def _screen_by_name(self, name: Optional[str]) -> Any:
        if not name:
            return None
        for screen in QGuiApplication.screens():
            try:
                if screen.name() == name:
                    return screen
            except Exception:
                continue
        return None

    def _nearest_screen(self, point: QPoint) -> Any:
        screens = QGuiApplication.screens()
        if not screens:
            return None
        screen = QGuiApplication.screenAt(point)
        if screen is not None:
            return screen

        def distance(candidate: Any) -> int:
            rectangle = candidate.availableGeometry()
            dx = 0
            dy = 0
            if point.x() < rectangle.left():
                dx = rectangle.left() - point.x()
            elif point.x() > rectangle.right():
                dx = point.x() - rectangle.right()
            if point.y() < rectangle.top():
                dy = rectangle.top() - point.y()
            elif point.y() > rectangle.bottom():
                dy = point.y() - rectangle.bottom()
            return dx * dx + dy * dy

        return min(screens, key=distance)

    def _clamp_card_rect(self, x: int, y: int, width: int, height: int, screen: Any) -> Tuple[int, int, Any]:
        if screen is None:
            screen = self._primary_screen()
        if screen is None:
            return x, y, None
        available = screen.availableGeometry()
        max_x = available.left() + max(0, available.width() - width)
        max_y = available.top() + max(0, available.height() - height)
        return (
            max(available.left(), min(x, max_x)),
            max(available.top(), min(y, max_y)),
            screen,
        )

    def _center_screen(self) -> Any:
        saved = self._positions.get(CENTER_STYLE, {})
        screen = self._screen_by_name(saved.get("screen"))
        if screen is None and "x" in saved and "y" in saved:
            screen = self._nearest_screen(QPoint(int(saved["x"]) + 40, int(saved["y"]) + BAR_HEIGHT // 2))
        if screen is None and self._style == CENTER_STYLE:
            screen = self._nearest_screen(QPoint(self.x() + self.width() // 2, self.y() + BAR_HEIGHT // 2))
        if screen is None:
            screen = self._primary_screen()
        return screen

    def _bar_layout(self, centered: bool) -> Tuple[List[Tuple[str, str, float, float]], float, float, float]:
        """返回顶部条布局数据：[(指标, 当前文本, 固定槽宽, 项宽)], 间距, 进度条宽, 图标间距。"""
        if centered:
            icon_gap = CENTER_ICON_GAP
            bar_width = CENTER_BAR_WIDTH
            gap = CENTER_ITEM_GAP
        else:
            icon_gap = ICON_GAP
            bar_width = 40.0
            gap = 14.0
        metrics = QFontMetricsF(self._font_compact)
        items: List[Tuple[str, str, float, float]] = []
        for key in self._visible_metrics():
            text = self._metric_value_text(key)
            template = VALUE_SLOT_TEMPLATES.get(key, text)
            slot_width = float(math.ceil(metrics.horizontalAdvance(template) + 1.0))
            item_width = ICON_SIZE + icon_gap + slot_width
            if key in ("cpu", "mem") and self._show_bars:
                item_width += 5.0 + bar_width
            items.append((key, text, slot_width, item_width))
        return items, gap, bar_width, icon_gap

    def _center_required_width(self) -> int:
        items, gap, _bar_width, _icon_gap = self._bar_layout(True)
        if not items:
            hint_width = QFontMetricsF(self._font_hint).horizontalAdvance(EMPTY_HINT)
            return int(math.ceil(hint_width + 2.0 * CENTER_SIDE_PADDING + 2.0))
        content_width = sum(item[3] for item in items) + gap * (len(items) - 1)
        return int(math.ceil(content_width + 2.0 * CENTER_SIDE_PADDING + 2.0))

    def _center_min_percent_for(self, screen: Any) -> int:
        required = self._center_required_width()
        if screen is None:
            return CENTER_WIDTH_MIN_PERCENT
        full_width = max(1, screen.geometry().width())
        minimum = int(math.ceil(required * 100.0 / float(full_width)))
        return max(CENTER_WIDTH_MIN_PERCENT, min(100, minimum))

    def _center_min_percent(self) -> int:
        return self._center_min_percent_for(self._center_screen())

    def _center_geometry_for(self, screen: Any) -> Tuple[QRect, int, int]:
        required = self._center_required_width()
        if screen is None:
            return QRect(0, 0, required, BAR_HEIGHT), self._center_width_percent, CENTER_WIDTH_MIN_PERCENT
        full_width = max(1, screen.geometry().width())
        available = screen.availableGeometry()
        minimum = self._center_min_percent_for(screen)
        percent = max(minimum, min(100, self._center_width_percent))
        desired_width = int(round(full_width * percent / 100.0))
        width = max(required, desired_width)
        # 工作区足够时，宽度不超过工作区；极窄屏幕下优先保证 UI 不溢出窗口。
        width = min(width, max(required, available.width()))
        width = max(1, width)
        x = available.x() + (available.width() - width) // 2
        y = available.y()
        return QRect(x, y, width, BAR_HEIGHT), percent, minimum

    def _update_center_geometry_if_needed(self, force: bool = False) -> bool:
        if self._style != CENTER_STYLE:
            return False
        screen = self._center_screen()
        if screen is None:
            return False
        rect, percent, _minimum = self._center_geometry_for(screen)
        changed = False
        if percent != self._center_width_percent:
            self._center_width_percent = percent
            changed = True
        if force or self.geometry() != rect:
            self.setGeometry(rect)
            changed = True
        self._positions[CENTER_STYLE] = {
            "x": rect.x(),
            "y": rect.y(),
            "screen": screen.name(),
        }
        return changed

    def _place_bar(self) -> None:
        saved = self._positions.get("bar", {})
        screen = self._screen_by_name(saved.get("screen"))
        if screen is None and "x" in saved and "y" in saved:
            screen = self._nearest_screen(QPoint(int(saved["x"]) + 40, int(saved["y"]) + BAR_HEIGHT // 2))
        if screen is None:
            screen = self._primary_screen()
        if screen is None:
            return
        available = screen.availableGeometry()
        self.setGeometry(available.x(), available.y(), available.width(), BAR_HEIGHT)
        self._positions["bar"] = {
            "x": available.x(),
            "y": available.y(),
            "screen": screen.name(),
        }

    def _place_card(self, height: int) -> None:
        saved = self._positions.get("card", {})
        primary = self._primary_screen()
        if "x" in saved and "y" in saved:
            x, y = int(saved["x"]), int(saved["y"])
            screen = self._nearest_screen(QPoint(x + CARD_WIDTH // 2, y + height // 2))
        else:
            if primary is None:
                return
            available = primary.availableGeometry()
            x = available.left() + available.width() - CARD_WIDTH - 24
            y = available.top() + 64
            screen = primary
        x, y, screen = self._clamp_card_rect(x, y, CARD_WIDTH, height, screen)
        self.setGeometry(x, y, CARD_WIDTH, height)
        self._positions["card"] = {"x": x, "y": y}

    def _clamp_current_card(self) -> None:
        height = self.height()
        x, y = self.x(), self.y()
        screen = self._nearest_screen(QPoint(x + CARD_WIDTH // 2, y + height // 2))
        x, y, _screen = self._clamp_card_rect(x, y, CARD_WIDTH, height, screen)
        self.move(x, y)
        self._positions["card"] = {"x": x, "y": y}

    def _apply_style_geometry(self) -> None:
        was_applying = self._applying_geometry
        self._applying_geometry = True
        try:
            if self._style in ("bar", CENTER_STYLE):
                self.setMinimumWidth(0)
                self.setMaximumWidth(16777215)
                self.setFixedHeight(BAR_HEIGHT)
                if self._style == "bar":
                    self._place_bar()
                else:
                    self._update_center_geometry_if_needed(force=True)
            else:
                height = self._card_content_height()
                self.setFixedWidth(CARD_WIDTH)
                self.setFixedHeight(height)
                self._place_card(height)
            self._sync_cursor()
        finally:
            self._applying_geometry = was_applying

    def _capture_geometry(self) -> None:
        if self._applying_geometry:
            return
        if self._style in ("bar", CENTER_STYLE):
            screen = self._nearest_screen(QPoint(self.x() + max(1, self.width() // 2), self.y() + self.height() // 2))
            entry: Dict[str, Any] = {"x": self.x(), "y": self.y()}
            if screen is not None:
                entry["screen"] = screen.name()
            self._positions[self._style] = entry
        else:
            self._positions["card"] = {"x": self.x(), "y": self.y()}

    def _card_content_height(self) -> int:
        rows = self._visible_metrics()
        if not rows:
            return 56
        return int(round(2.0 * CARD_PADDING_Y + sum(self._row_height(key) for key in rows)))

    def _row_height(self, key: str) -> int:
        if key == "network":
            return 36
        if self._show_bars and key in ("cpu", "mem"):
            return 36
        return 28

    def _update_card_size_if_needed(self) -> None:
        if self._style != "card":
            return
        desired = self._card_content_height()
        if desired == self.height():
            return
        was_applying = self._applying_geometry
        self._applying_geometry = True
        try:
            self.setFixedHeight(desired)
            self._clamp_current_card()
        finally:
            self._applying_geometry = was_applying

    def _reapply_window_flags(self, capture: bool = True) -> None:
        if capture:
            self._capture_geometry()
        was_visible = self.isVisible()
        self._applying_geometry = True
        try:
            self.setWindowFlags(self._window_flags())
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAutoFillBackground(False)
            self._apply_style_geometry()
            self._sync_cursor()
        finally:
            self._applying_geometry = False
        if was_visible:
            self.show()
        self.update()

    def _sync_cursor(self) -> None:
        if self._dragging:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        elif self._click_through:
            self.unsetCursor()
        elif self._style == "card":
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def _set_style(self, style: str) -> None:
        if style not in ("bar", CENTER_STYLE, "card") or style == self._style:
            self._sync_menu()
            return
        self._capture_geometry()
        self._style = style
        self._dragging = False
        self._reapply_window_flags(capture=False)
        self.update()
        self._sync_menu()
        self._schedule_save()

    # ---------- 数据更新与展示 ----------

    def _metric_available(self, key: str) -> bool:
        if key in CORE_PLACEHOLDER_METRICS:
            return True
        return self._values.get(key) is not None

    def _visible_metrics(self) -> List[str]:
        return [
            key
            for key in METRIC_ORDER
            if self._metrics.get(key, False) and self._metric_available(key)
        ]

    def _metric_value_text(self, key: str) -> str:
        if key == "cpu":
            value = self._values.get("cpu")
            return "—" if value is None else f"{value}%"
        if key == "mem":
            value = self._values.get("mem")
            return "—" if value is None else f"{value}%"
        if key == "network":
            up = self._values.get("net_up") or "—"
            down = self._values.get("net_down") or "—"
            return f"↑ {up}  ↓ {down}"
        value = self._values.get(key)
        if value is None:
            return "—"
        if key in ("gpu_usage", "vram"):
            return f"{value}%"
        return str(value)

    def _build_tooltip_text(self) -> str:
        lines = ["NanoPerf"]
        top: List[str] = []
        if self._values.get("cpu") is not None:
            top.append(f"CPU {self._values['cpu']}%")
        if self._values.get("mem") is not None:
            top.append(f"内存 {self._values['mem']}%")
        hardware: List[str] = []
        if self._values.get("cpu_temp") is not None:
            hardware.append(f"CPU 温度 {self._values['cpu_temp']}")
        if self._values.get("gpu_temp") is not None:
            hardware.append(f"显卡温度 {self._values['gpu_temp']}")
        if self._values.get("gpu_usage") is not None:
            hardware.append(f"显卡占用 {self._values['gpu_usage']}%")
        if self._values.get("vram") is not None:
            hardware.append(f"显存占用 {self._values['vram']}%")
        network = ""
        if self._values.get("net_up") is not None or self._values.get("net_down") is not None:
            network = f"↑ {self._values.get('net_up') or '—'}  ↓ {self._values.get('net_down') or '—'}"
        if top:
            lines.append(" · ".join(top))
        if network:
            lines.append(network)
        if hardware:
            lines.append(" · ".join(hardware))
        if len(lines) == 1:
            lines.append("正在采集…")
        return "\n".join(lines)

    def _refresh_view(self, force: bool = False) -> None:
        self.update()
        tooltip = self._build_tooltip_text()
        if force or tooltip != self._last_window_tooltip:
            self._last_window_tooltip = tooltip
            self.setToolTip(tooltip)
        if self._tray is not None:
            cpu = self._values.get("cpu")
            if force or cpu != self._last_icon_cpu:
                self._last_icon_cpu = cpu
                self._tray.setIcon(make_tray_icon(cpu))
            if force or tooltip != self._last_tray_tooltip:
                self._last_tray_tooltip = tooltip
                self._tray.setToolTip(tooltip)

    def _on_basic_sample(self, payload: Dict[str, Any]) -> None:
        changed = False
        for key in ("cpu", "mem", "net_up", "net_down"):
            if key in payload and self._values.get(key) != payload[key]:
                self._values[key] = payload[key]
                changed = True
        if changed:
            # 数值只在固定槽位内变化，不触发宽度/位置重算。
            self._refresh_view()

    def _on_hardware_sample(self, payload: Dict[str, Any]) -> None:
        old_visible = self._visible_metrics()
        changed = False
        for key in HARDWARE_VALUE_KEYS:
            if key in payload and self._values.get(key) != payload[key]:
                self._values[key] = payload[key]
                changed = True
        if not changed:
            return
        new_visible = self._visible_metrics()
        if new_visible != old_visible:
            # 只有指标可见集合发生变化（例如温度源首次可用）才属于布局结构变化。
            if self._style == CENTER_STYLE:
                old_percent = self._center_width_percent
                self._update_center_geometry_if_needed()
                self._sync_center_width_controls()
                if old_percent != self._center_width_percent:
                    self._schedule_save()
            else:
                self._update_card_size_if_needed()
        self._refresh_view()

    # ---------- 生命周期 ----------

    def start_telemetry(self) -> None:
        if self._workers:
            return
        self._bridge = TelemetryBridge(self)
        self._bridge.basic.connect(self._on_basic_sample)
        self._bridge.hardware.connect(self._on_hardware_sample)
        interval_getter = lambda: self._refresh_ms / 1000.0
        basic = BasicSampler(self._bridge, self._stop_event, self._basic_wake, interval_getter)
        hardware = HardwareSampler(self._bridge, self._stop_event, self._hardware_wake, interval_getter)
        self._workers = [basic, hardware]
        basic.start()
        hardware.start()

    def _current_config(self) -> Dict[str, Any]:
        self._capture_geometry()
        return {
            "version": 1,
            "style": self._style,
            "theme": self._theme,
            "transparency": self._transparency,
            "always_on_top": self._always_on_top,
            "click_through": self._click_through,
            "show_bars": self._show_bars,
            "refresh_ms": self._refresh_ms,
            "center_width_percent": self._center_width_percent,
            "metrics": {key: bool(self._metrics.get(key, True)) for key in METRIC_ORDER},
            "positions": {
                style: dict(entry)
                for style, entry in self._positions.items()
                if isinstance(entry, dict)
            },
        }

    def _schedule_save(self) -> None:
        if self._shutdown_done:
            return
        timer = getattr(self, "_save_timer", None)
        if timer is not None:
            timer.start()

    def _save_config_now(self) -> bool:
        try:
            return save_config(self._config_path, self._current_config())
        except Exception:
            return False

    def shutdown(self) -> None:
        if self._shutdown_done:
            return
        timer = getattr(self, "_save_timer", None)
        if timer is not None:
            timer.stop()
        self._save_config_now()
        self._shutdown_done = True
        self._stop_event.set()
        self._basic_wake.set()
        self._hardware_wake.set()
        for worker in self._workers:
            try:
                worker.join(timeout=0.5)
            except Exception:
                pass
        if self._tray is not None:
            try:
                self._tray.hide()
            except Exception:
                pass

    def _quit(self) -> None:
        self.shutdown()
        QApplication.instance().quit()

    # ---------- 鼠标、菜单与绘制 ----------

    def mousePressEvent(self, event: Any) -> None:
        if (
            self._style == "card"
            and event.button() == Qt.MouseButton.LeftButton
            and not self._click_through
        ):
            self._dragging = True
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._sync_cursor()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: Any) -> None:
        if (
            self._dragging
            and self._style == "card"
            and bool(event.buttons() & Qt.MouseButton.LeftButton)
        ):
            global_pos = event.globalPosition().toPoint()
            proposed = global_pos - self._drag_offset
            screen = QGuiApplication.screenAt(global_pos) or self._nearest_screen(proposed)
            x, y, _screen = self._clamp_card_rect(
                proposed.x(), proposed.y(), self.width(), self.height(), screen
            )
            self.move(x, y)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: Any) -> None:
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self._capture_geometry()
            self._sync_cursor()
            self._schedule_save()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event: Any) -> None:
        self._sync_menu()
        self._menu.popup(event.globalPos())
        event.accept()

    def closeEvent(self, event: Any) -> None:
        # 无边框窗口没有关闭按钮；Alt+F4 等同隐藏到托盘，退出请用菜单。
        if self._shutdown_done:
            event.accept()
            return
        event.ignore()
        self._set_widget_visible(False)

    def paintEvent(self, event: Any) -> None:
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

            background_opacity = 1.0 - max(0, min(100, self._transparency)) / 100.0
            if background_opacity > 0.0:
                path = self._background_path(inset=False)
                painter.setOpacity(background_opacity)
                gradient = QLinearGradient(0.0, 0.0, 0.0, float(self.height()))
                gradient.setColorAt(0.0, QColor(self._palette.surface_top))
                gradient.setColorAt(1.0, QColor(self._palette.surface_bottom))
                painter.fillPath(path, QBrush(gradient))
                border_color = QColor(self._palette.border)
                border_color.setAlpha(self._palette.border_alpha)
                painter.setPen(QPen(border_color, 1.0))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(self._background_path(inset=True))
                painter.setOpacity(1.0)

            if self._style in ("bar", CENTER_STYLE):
                self._paint_bar(painter)
            else:
                self._paint_card(painter)
        finally:
            painter.end()

    def _background_path(self, inset: bool) -> QPainterPath:
        width = float(self.width())
        height = float(self.height())
        if inset:
            left, top = 0.5, 0.5
            right, bottom = width - 0.5, height - 0.5
        else:
            left, top = 0.0, 0.0
            right, bottom = width, height
        path = QPainterPath()
        if self._style in ("bar", CENTER_STYLE):
            radius = 9.0 if self._style == "bar" else 10.0
            path.moveTo(left, top)
            path.lineTo(right, top)
            path.lineTo(right, bottom - radius)
            path.quadTo(right, bottom, right - radius, bottom)
            path.lineTo(left + radius, bottom)
            path.quadTo(left, bottom, left, bottom - radius)
            path.closeSubpath()
        else:
            path.addRoundedRect(QRectF(left, top, right - left, bottom - top), 13.0, 13.0)
        return path

    def _paint_empty_hint(self, painter: QPainter, color: str) -> None:
        painter.setFont(self._font_hint)
        painter.setPen(QColor(color))
        painter.drawText(
            QRectF(8.0, 0.0, max(0.0, self.width() - 16.0), float(self.height())),
            Qt.AlignmentFlag.AlignCenter,
            EMPTY_HINT,
        )

    def _paint_bar(self, painter: QPainter) -> None:
        centered = self._style == CENTER_STYLE
        items, gap, bar_width, icon_gap = self._bar_layout(centered)
        if not items:
            self._paint_empty_hint(painter, self._palette.muted)
            return
        widths = [item[3] for item in items]
        sum_widths = sum(widths)
        content_width = sum_widths + gap * (len(items) - 1)
        if centered:
            # 置顶居中样式的窗口宽度始终不小于内容需求，直接让整组 UI 水平居中。
            x = (float(self.width()) - content_width) / 2.0
        else:
            available = max(0.0, self.width() - 28.0)
            if len(items) > 1 and content_width > available:
                gap = max(6.0, (available - sum_widths) / float(len(items) - 1))
            x = 14.0
        center_y = self.height() / 2.0
        metrics = QFontMetricsF(self._font_compact)
        painter.setFont(self._font_compact)
        for index, (key, text, slot_width, width) in enumerate(items):
            if not centered and x + width > self.width() - 4.0 and index > 0:
                break
            accent = QColor(self._palette.icons[key])
            draw_metric_icon(painter, key, x, center_y - ICON_SIZE / 2.0, ICON_SIZE, self._palette.icons[key])
            x += ICON_SIZE + icon_gap
            # 槽位宽度只由静态最坏模板决定；极端超长文本在槽位内省略，绝不推动布局。
            display_text = metrics.elidedText(text, Qt.TextElideMode.ElideRight, max(0.0, slot_width - 1.0))
            painter.setPen(QColor(self._palette.text))
            painter.drawText(
                QRectF(x, 0.0, slot_width, float(self.height())),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                display_text,
            )
            x += slot_width
            if key in ("cpu", "mem") and self._show_bars:
                value = self._values.get(key)
                x += 5.0
                draw_progress_bar(
                    painter,
                    QRectF(x, center_y - 2.0, bar_width, 4.0),
                    0.0 if value is None else float(value),
                    accent,
                    self._palette,
                )
                x += bar_width
            x += gap

    def _paint_card(self, painter: QPainter) -> None:
        rows = self._visible_metrics()
        if not rows:
            self._paint_empty_hint(painter, self._palette.muted)
            return
        width = float(self.width())
        right = width - 12.0
        name_x = 12.0 + ICON_SIZE + 8.0
        y = CARD_PADDING_Y
        for key in rows:
            row_height = float(self._row_height(key))
            accent = QColor(self._palette.icons[key])
            has_bar = self._show_bars and key in ("cpu", "mem")
            if key == "network":
                center_y = y + row_height / 2.0
                draw_metric_icon(painter, key, 12.0, center_y - ICON_SIZE / 2.0, ICON_SIZE, self._palette.icons[key])
                painter.setFont(self._font_name)
                painter.setPen(QColor(self._palette.muted))
                painter.drawText(
                    QRectF(name_x, y, 90.0, row_height),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    METRIC_LABELS[key],
                )
                painter.setFont(self._font_value_small)
                painter.setPen(QColor(self._palette.text))
                up = self._values.get("net_up") or "—"
                down = self._values.get("net_down") or "—"
                painter.drawText(
                    QRectF(right - 140.0, y + 3.0, 140.0, 15.0),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    f"↑ {up}",
                )
                painter.drawText(
                    QRectF(right - 140.0, y + 18.0, 140.0, 15.0),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    f"↓ {down}",
                )
            else:
                top_center = y + (12.0 if has_bar else row_height / 2.0)
                draw_metric_icon(
                    painter, key, 12.0, top_center - ICON_SIZE / 2.0, ICON_SIZE, self._palette.icons[key]
                )
                painter.setFont(self._font_name)
                painter.setPen(QColor(self._palette.muted))
                painter.drawText(
                    QRectF(name_x, top_center - 10.0, max(40.0, right - name_x - 90.0), 20.0),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    METRIC_LABELS[key],
                )
                painter.setFont(self._font_value)
                painter.setPen(QColor(self._palette.text))
                painter.drawText(
                    QRectF(right - 160.0, top_center - 10.0, 160.0, 20.0),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    self._metric_value_text(key),
                )
                if has_bar:
                    value = self._values.get(key)
                    draw_progress_bar(
                        painter,
                        QRectF(name_x, y + 27.0, max(0.0, right - name_x), 3.0),
                        0.0 if value is None else float(value),
                        accent,
                        self._palette,
                    )
            y += row_height


# ---------------------------------------------------------------------------
# 程序入口
# ---------------------------------------------------------------------------


def main() -> int:
    app: Optional[QApplication] = None
    try:
        try:
            QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
                Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
            )
        except Exception:
            pass
        app = QApplication(sys.argv)
        app.setApplicationName(APP_NAME)
        app.setApplicationDisplayName(APP_NAME)
        app.setApplicationVersion(APP_VERSION)
        app.setOrganizationName(APP_NAME)
        app.setStyle("Fusion")
        disable_ui_effects()
        app.setQuitOnLastWindowClosed(False)

        window = NanoPerfWindow(app)
        app.aboutToQuit.connect(window.shutdown)
        window.show()
        window.start_telemetry()
        return app.exec()
    except Exception as exc:
        if app is not None:
            try:
                QMessageBox.critical(
                    None,
                    "NanoPerf",
                    f"NanoPerf 启动失败：{type(exc).__name__}: {exc}\n\n"
                    "请确认依赖安装完整、程序目录可写，然后重新启动。",
                )
            except Exception:
                pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())


# ============================================================================
# PyInstaller 打包优化命令（在项目目录中执行；需保留同目录的 NanoPerf.ico）
#
# pyinstaller --noconfirm --clean --onefile --windowed --name NanoPerf --icon NanoPerf.ico --optimize 2 --exclude-module tkinter --exclude-module unittest --exclude-module pydoc --exclude-module doctest --exclude-module pip --exclude-module setuptools --exclude-module wheel --exclude-module PyQt6.QtNetwork --exclude-module PyQt6.QtQml --exclude-module PyQt6.QtQuick --exclude-module PyQt6.QtOpenGL --exclude-module PyQt6.QtDBus --exclude-module PyQt6.QtTest --exclude-module PyQt6.QtSql --exclude-module PyQt6.QtXml --exclude-module PyQt6.QtSvg NanoPerf.py
# ============================================================================

"""Purge OS v2 - Windows cleaner (PySide6). Run: python main.py"""
import ctypes, glob, hashlib, json, math, os, platform, queue, re, shutil, subprocess, sys, time, winreg
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import psutil
import qtawesome as qta
from PySide6.QtCore import (QEasingCurve, QFileInfo, QPointF, QRectF, QSize, Qt, QThread, QTimer,
                            QVariantAnimation, Signal)
from PySide6.QtGui import (QBrush, QColor, QFont, QFontDatabase, QFontMetrics, QIcon, QLinearGradient, QPainter,
                           QPainterPath, QPen, QPixmap, QRadialGradient)
from PySide6.QtWidgets import (QAbstractButton, QApplication, QCheckBox, QComboBox, QFileDialog,
                               QFileIconProvider, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QProgressBar,
                               QPushButton, QScrollArea, QSizePolicy, QSlider, QStackedWidget, QSystemTrayIcon, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)
from send2trash import send2trash

# ---- palette (navy -> purple -> plum -> pink) ----
NAVY, PURPLE, PLUM, PINK, HOT = "#12336B", "#5B3874", "#9B3B6C", "#C23E73", "#E0356F"

REDUCED_MOTION = False  # True -> no spring / inertia / zoom animations
SPRING_K, SPRING_C, FLICK_MIN = 380.0, 32.0, 500.0
HOME = os.path.expanduser("~")
LOCAL = os.environ.get("LOCALAPPDATA", "")
ROAMING = os.environ.get("APPDATA", "")
WINDIR = os.environ.get("WINDIR", r"C:\Windows")
PROTECTED = [WINDIR, r"C:\Program Files", r"C:\Program Files (x86)", r"C:\ProgramData\Microsoft"]
ROOTS = {os.path.normcase(x) for x in (WINDIR, r"C:\Program Files", r"C:\Program Files (x86)", r"C:\ProgramData",
                                       os.path.join(WINDIR, "System32"), HOME, LOCAL, ROAMING) if x}
ICONS = QFileIconProvider()

APP_NAME, APP_VERSION = "Purge OS", "1.0.0"  # bump APP_VERSION on every release
ASSETS = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), "assets")
DISPLAY_FONT = ""  # filled at startup with Victory Striker Sans if the font file is found


def load_display_font():
    fam = ""
    for path in glob.glob(os.path.join(ASSETS, "fonts", "*.[to]tf")):
        fid = QFontDatabase.addApplicationFont(path)
        fams = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
        if fams and (not fam or "victory" in os.path.basename(path).lower()):
            fam = fams[0]
    return fam

SETTINGS_DIR = os.path.join(ROAMING, "PurgeOS")
SETTINGS_FILE = os.path.join(SETTINGS_DIR, "settings.json")
DEFAULTS = dict(transparent=True, opacity=88, blur=False, wallpaper="", dim=55, reduce_motion=False)
SETTINGS = {**DEFAULTS, "hidden": [], "tray": False, "autoclean": "off", "last_autoclean": 0.0, "autostart": False}


def load_settings():
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            SETTINGS.update(json.load(f))
    except (OSError, ValueError):
        pass


def save_settings():
    try:
        os.makedirs(SETTINGS_DIR, exist_ok=True)
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(SETTINGS, f, indent=1)
    except OSError:
        pass


_old = os.path.join(ROAMING, "KitsuneClean")
if os.path.isdir(_old) and not os.path.exists(SETTINGS_DIR):
    try:
        os.rename(_old, SETTINGS_DIR)
    except OSError:
        pass
load_settings()
if SETTINGS.get("wallpaper"):
    SETTINGS["wallpaper"] = SETTINGS["wallpaper"].replace("KitsuneClean", "PurgeOS")
REDUCED_MOTION = bool(SETTINGS["reduce_motion"])


def fmt(n):
    n = max(n, 0)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.2f} {u}"
        n /= 1024


def is_protected(path):
    p = os.path.normcase(os.path.abspath(path))
    if os.path.dirname(p) == p:
        return True
    return any(p == os.path.normcase(x) or p.startswith(os.path.normcase(x) + os.sep) for x in PROTECTED)


def bad_dir(p):
    n = os.path.normcase(os.path.abspath(p))
    return os.path.dirname(n) == n or n in ROOTS or n.startswith(os.path.normcase(WINDIR) + os.sep)


SIZE_CACHE = {}  # folder path -> total bytes (filled by every scan, makes zoom/back instant)
WORKERS = min(32, (os.cpu_count() or 4) * 4)


def reparse(st):  # symlinks, junctions, OneDrive placeholders: skip (no double counting, no cloud downloads)
    return bool(getattr(st, "st_file_attributes", 0) & 0x400)


def dir_size(path, stop=lambda: False):
    total, stack = 0, [path]
    while stack and not stop():
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                        if reparse(st):
                            continue
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        else:
                            total += st.st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


def scan_one(d):
    total, subs = 0, []
    try:
        with os.scandir(d) as it:
            for e in it:
                try:
                    st = e.stat(follow_symlinks=False)
                    if reparse(st):
                        continue
                    if e.is_dir(follow_symlinks=False):
                        subs.append(e.path)
                    else:
                        total += st.st_size
                except OSError:
                    pass
    except OSError:
        pass
    return d, total, subs


MDI = {"broom": "broom", "sparkle": "creation", "chart-donut": "chart-donut", "squares-four": "view-grid",
       "gauge": "gauge", "gear": "cog", "globe": "web", "image": "image", "arrow-up": "arrow-up",
       "house": "home", "circles-three": "chart-bubble", "list-bullets": "format-list-bulleted",
       "folder-fill": "folder", "file": "file", "folder-open": "folder-open", "trash": "trash-can",
       "app-window": "application", "cpu": "cpu-64-bit", "memory": "memory", "hard-drives": "harddisk",
       "battery-full": "battery", "copy": "content-copy", "rocket-launch": "rocket-launch",
       "arrow-clockwise": "refresh", "wifi-high": "wifi", "heartbeat": "heart-pulse", "graphics-card": "expansion-card", "list-checks": "format-list-checks", "eye-slash": "eye-off", "file-magnifying-glass": "file-search", "wrench": "wrench", "image-square": "image-area", "folder-plus": "folder-search"}
_ic = {}


def icon(name, color="#EAF2FF"):
    key = (name, color)
    if key not in _ic:
        out = QIcon()
        for spec in (f"ph.{name}", f"mdi6.{MDI.get(name, 'help-circle-outline')}"):
            try:
                out = qta.icon(spec, color=color)
                break
            except Exception:
                continue
        _ic[key] = out
    return _ic[key]


def file_icon(path, fallback="app-window"):
    if path and os.path.isfile(path):
        i = ICONS.icon(QFileInfo(path))
        if not i.isNull():
            return i
    return icon(fallback, "#ffd3e3")


def parse_exe(s):
    m = re.match(r'\s*"([^"]+)"', s or "") or re.match(r'\s*([^\s"]+?\.(?:exe|ico|dll))', s or "", re.I)
    return m.group(1) if m else ""


def parse_icon(s):
    s = (s or "").strip()
    if s.startswith('"'):
        return s[1:].split('"')[0]
    return re.sub(r",\s*-?\d+$", "", s)


# ------------------------------------------------------------------ workers
class DirScanner(QThread):
    item, progress = Signal(dict), Signal(int)

    def __init__(self, path):
        super().__init__()
        self.path, self._stop = path, False

    def stop(self):
        self._stop = True

    def run(self):
        try:
            entries = list(os.scandir(self.path))
        except OSError:
            return
        roots = []
        for e in entries:
            if self._stop:
                return
            try:
                st = e.stat(follow_symlinks=False)
                if reparse(st):
                    continue
                if e.is_dir(follow_symlinks=False):
                    if e.path in SIZE_CACHE:
                        self.item.emit(dict(name=e.name, path=e.path, size=SIZE_CACHE[e.path], is_dir=True, mtime=st.st_mtime))
                    else:
                        roots.append((e.path, e.name, st.st_mtime))
                else:
                    self.item.emit(dict(name=e.name, path=e.path, size=st.st_size, is_dir=False, mtime=st.st_mtime))
            except OSError:
                pass
        if roots and not self._stop:
            self.walk(roots)

    def walk(self, roots):
        """Parallel directory walk: every folder is its own task, finished folders stream out immediately."""
        pool, q = ThreadPoolExecutor(WORKERS), queue.Queue()
        meta = {p: (n, m) for p, n, m in roots}
        owner, members, outstanding = {}, {}, {}
        direct, parent, active, count = {}, {}, 0, 0

        def submit(p):
            pool.submit(scan_one, p).add_done_callback(q.put)

        for p in meta:
            owner[p], members[p], outstanding[p] = p, [p], 1
            submit(p)
            active += 1
        try:
            while active > 0 and not self._stop:
                try:
                    fut = q.get(timeout=0.2)
                except queue.Empty:
                    continue
                active -= 1
                try:
                    d, total, subs = fut.result()
                except Exception:
                    continue
                direct[d] = total
                o = owner[d]
                for s in subs:
                    owner[s], parent[s] = o, d
                    members[o].append(s)
                    submit(s)
                active += len(subs)
                outstanding[o] += len(subs) - 1
                count += 1
                if count % 60 == 0:
                    self.progress.emit(count)
                if outstanding[o] == 0:
                    sizes = {m: direct.get(m, 0) for m in members[o]}
                    for m in reversed(members[o]):
                        if m in parent:
                            sizes[parent[m]] += sizes[m]
                    SIZE_CACHE.update(sizes)
                    n, mt = meta[o]
                    self.item.emit(dict(name=n, path=o, size=sizes[o], is_dir=True, mtime=mt))
                    del members[o]
        finally:
            pool.shutdown(wait=False, cancel_futures=True)


class JunkScanner(QThread):
    result = Signal(str, int)

    def __init__(self, cats):
        super().__init__()
        self.cats = cats

    def run(self):
        with ThreadPoolExecutor(4) as pool:
            futs = {pool.submit(lambda c: sum(size_of_target(t) for t in c["targets"]), c): k for k, c in self.cats.items()}
            for f in as_completed(futs):
                try:
                    self.result.emit(futs[f], f.result())
                except Exception:
                    self.result.emit(futs[f], 0)


class AppSizer(QThread):
    done = Signal(int, int)

    def __init__(self, apps):
        super().__init__()
        self.apps, self._stop = apps, False

    def stop(self):
        self._stop = True

    def run(self):
        with ThreadPoolExecutor(6) as pool:
            futs = {pool.submit(lambda a: dir_size(a["dir"], lambda: self._stop) if a["dir"] else 0, a): a for a in self.apps}
            for f in as_completed(futs):
                if self._stop:
                    for x in futs:
                        x.cancel()
                    return
                a = futs[f]
                try:
                    self.done.emit(a["id"], max(f.result(), a["est"]))
                except Exception:
                    pass


class DupScanner(QThread):
    found, status = Signal(list), Signal(str)

    def __init__(self, root, min_size):
        super().__init__()
        self.root, self.min, self._stop = root, min_size, False

    def stop(self):
        self._stop = True

    @staticmethod
    def digest(path, limit=None):
        h = hashlib.blake2b()
        with open(path, "rb") as f:
            if limit:
                h.update(f.read(limit))
            else:
                while chunk := f.read(4 << 20):
                    h.update(chunk)
        return h.digest()

    def hash_many(self, paths, limit, label):
        out = {}
        with ThreadPoolExecutor(8) as pool:
            futs = {pool.submit(self.digest, p, limit): p for p in paths}
            for i, f in enumerate(as_completed(futs)):
                if self._stop:
                    for x in futs:
                        x.cancel()
                    return None
                try:
                    out[futs[f]] = f.result()
                except OSError:
                    pass
                if i % 25 == 0:
                    self.status.emit(f"{label} {i + 1:,}/{len(futs):,}")
        return out

    def run(self):
        by_size, n, last = {}, 0, 0.0
        skip = {"$recycle.bin", "system volume information", "node_modules", ".git", "windows"}
        stack = [self.root]
        while stack and not self._stop:
            try:
                with os.scandir(stack.pop()) as it:
                    for e in it:
                        try:
                            st = e.stat(follow_symlinks=False)
                            if reparse(st):
                                continue
                            if e.is_dir(follow_symlinks=False):
                                if e.name.lower() not in skip and not is_protected(e.path):
                                    stack.append(e.path)
                            elif st.st_size >= self.min:
                                by_size.setdefault(st.st_size, []).append(e.path)
                                n += 1
                        except OSError:
                            pass
            except OSError:
                pass
            if time.monotonic() - last > 0.2:
                last = time.monotonic()
                self.status.emit(f"Indexed {n:,} candidate files...")
        if self._stop:
            return
        size_of = {p: s for s, ps in by_size.items() if len(ps) > 1 for p in ps}
        quick = self.hash_many(list(size_of), 65536, "Quick check")
        if quick is None:
            return
        buckets = {}
        for p, d in quick.items():
            buckets.setdefault((size_of[p], d), []).append(p)
        survivors = [p for g in buckets.values() if len(g) > 1 for p in g]
        full = self.hash_many(survivors, None, "Verifying")
        if full is None:
            return
        final = {}
        for p, d in full.items():
            final.setdefault((size_of[p], d), []).append(p)
        self.found.emit([(k[0], g) for k, g in final.items() if len(g) > 1])


def size_of_target(t):
    if os.path.isdir(t):
        return dir_size(t)
    return sum(os.path.getsize(f) for f in glob.glob(t) if os.path.isfile(f))


def clean_target(t):
    freed, files = 0, []
    if os.path.isdir(t):
        for root, _, names in os.walk(t):
            files += [os.path.join(root, n) for n in names]
    else:
        files = glob.glob(t)
    for f in files:
        try:
            s = os.path.getsize(f)
            os.remove(f)
            freed += s
        except OSError:
            pass
    return freed


JUNK = {
    "temp": dict(title="User Temp Files", sub=os.environ.get("TEMP", ""), icon="broom",
                 targets=[os.environ.get("TEMP", "")]),
    "wintemp": dict(title="Windows Temp", sub=r"C:\Windows\Temp (needs admin for some files)", icon="gear",
                    targets=[r"C:\Windows\Temp"]),
    "browser": dict(title="Browser & App Caches", sub="Edge, Chrome, Brave, Discord, VS Code", icon="globe",
                    targets=[os.path.join(LOCAL, p) for p in (
                        r"Microsoft\Edge\User Data\Default\Cache", r"Google\Chrome\User Data\Default\Cache",
                        r"BraveSoftware\Brave-Browser\User Data\Default\Cache", r"discord\Cache",
                        r"Microsoft\Edge\User Data\Default\Code Cache")] + [os.path.join(ROAMING, r"Code\Cache")]),
    "thumbs": dict(title="Thumbnail & Crash Dumps", sub="Explorer thumbcache, CrashDumps", icon="image",
                   targets=[os.path.join(LOCAL, r"Microsoft\Windows\Explorer\thumbcache_*.db"),
                            os.path.join(LOCAL, "CrashDumps")]),
}


# ------------------------------------------------------------------ UI primitives
class Glass(QFrame):
    def __init__(self):
        super().__init__()
        self.setObjectName("glass")


def paint_radar(p, c, r):
    """Vector fallback of the radar icon, used only if assets/scan_button.png is missing."""
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(20, 82, 224))
    p.drawEllipse(c, r, r)
    pen = QPen(QColor("white"), r * 0.073)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    for k in (0.66, 0.386, 0.125):
        p.drawEllipse(c, r * k, r * k)
    a = math.radians(-42)
    p.drawLine(QPointF(c.x() + r * .125 * math.cos(a), c.y() + r * .125 * math.sin(a)),
               QPointF(c.x() + r * .66 * math.cos(a), c.y() + r * .66 * math.sin(a)))


def scrollable(widget):
    sc = QScrollArea()
    sc.setWidgetResizable(True)
    sc.setFrameShape(QFrame.NoFrame)
    sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    sc.setWidget(widget)
    sc.viewport().setAutoFillBackground(False)
    widget.setAutoFillBackground(False)
    return sc


class ElidedLabel(QLabel):
    """Single-line label that shortens long text with '...' (full text in the tooltip) instead of
    forcing its parent layout wider than the window."""

    def __init__(self, text="", mode=Qt.ElideRight):
        super().__init__()
        self._full, self._mode = "", mode
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(0)
        self.setText(text)

    def setText(self, t):
        self._full = t
        self.setToolTip(t)
        self._elide()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._elide()

    def _elide(self):
        QLabel.setText(self, QFontMetrics(self.font()).elidedText(self._full, self._mode, max(self.width() - 2, 10)))

    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height())


class RoundButton(QPushButton):
    """Radar icon button: pops on hover, squeezes on press, spins while scanning.
    Shows the icon when the text is 'Scan', otherwise a pink disc with the text (e.g. CLEAN)."""

    def __init__(self, text, size=120):
        super().__init__(text)
        self.d, self._s, self._rot = size, 1.0, 0.0
        self.setFixedSize(size + 64, size + 64)
        self.setCursor(Qt.PointingHandCursor)
        path = os.path.join(ASSETS, "scan_button.png")
        self._pm = QPixmap(path) if os.path.isfile(path) else QPixmap()
        self.pop = QVariantAnimation(self, duration=0 if REDUCED_MOTION else 140)
        self.pop.valueChanged.connect(self._set_scale)
        self.spin = QVariantAnimation(self, duration=1800, startValue=0.0, endValue=360.0, loopCount=-1)
        self.spin.valueChanged.connect(self._set_rot)

    def set_diameter(self, d):
        if d != self.d:
            self.d = d
            self.setFixedSize(d + 64, d + 64)
            self.update()

    def _set_scale(self, v):
        self._s = v
        self.update()

    def _set_rot(self, v):
        self._rot = v
        self.update()

    def _pop(self, to):
        self.pop.stop()
        self.pop.setStartValue(self._s)
        self.pop.setEndValue(to)
        self.pop.start()

    def enterEvent(self, e):
        self._pop(1.07)
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._pop(1.0)
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        self._pop(.94)
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        self._pop(1.07 if self.underMouse() else 1.0)
        super().mouseReleaseEvent(e)

    def set_busy(self, on):
        self.setEnabled(not on)
        self._pop(1.0)
        if on and not REDUCED_MOTION:
            self.spin.start()
        else:
            self.spin.stop()
            self._rot = 0.0
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        c = QPointF(self.width() / 2, self.height() / 2)
        r = self.d / 2 * self._s
        scan = self.text().strip().lower() == "scan"
        p.setOpacity(1.0 if self.isEnabled() or self.spin.state() == QVariantAnimation.Running else .5)
        col = QColor(40, 110, 255) if scan else QColor(HOT)
        glow = QRadialGradient(c, r * 1.5)
        glow.setColorAt(.62, QColor(col.red(), col.green(), col.blue(), 120))
        glow.setColorAt(1, QColor(col.red(), col.green(), col.blue(), 0))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(glow))
        p.drawEllipse(c, r * 1.5, r * 1.5)
        if scan:
            p.save()
            p.translate(c)
            p.rotate(self._rot)
            if not self._pm.isNull():
                side = 2 * r / 0.88  # the disc fills 88% of the PNG
                p.drawPixmap(QRectF(-side / 2, -side / 2, side, side), self._pm, QRectF(self._pm.rect()))
            else:
                paint_radar(p, QPointF(0, 0), r)
            p.restore()
        else:
            g = QRadialGradient(c - QPointF(r * .3, r * .35), r * 1.3)
            g.setColorAt(0, QColor("#ffb0cb"))
            g.setColorAt(.5, QColor(HOT))
            g.setColorAt(1, QColor(PLUM))
            p.setBrush(QBrush(g))
            p.setPen(QPen(QColor(255, 255, 255, 150), 2))
            p.drawEllipse(c, r, r)
            p.setPen(QColor("white"))
            p.setFont(QFont(DISPLAY_FONT or "Segoe UI", max(10, int(r * .36))))
            p.drawText(QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r), Qt.AlignCenter, self.text().upper())


class Header(QWidget):
    def __init__(self, title, sub):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 8)
        t, s = QLabel(title), QLabel(sub)
        t.setObjectName("h1")
        s.setObjectName("sub")
        s.setWordWrap(True)
        lay.addWidget(t)
        lay.addWidget(s)


class Switch(QAbstractButton):
    def __init__(self, on=False):
        super().__init__()
        self.setCheckable(True)
        self.setChecked(on)
        self.setFixedSize(46, 26)
        self.setCursor(Qt.PointingHandCursor)
        self._p = 1.0 if on else 0.0
        self.an = QVariantAnimation(self, duration=0 if REDUCED_MOTION else 160)
        self.an.valueChanged.connect(self._tick)
        self.toggled.connect(self.go)

    def _tick(self, v):
        self._p = v
        self.update()

    def go(self, on):
        self.an.stop()
        self.an.setStartValue(self._p)
        self.an.setEndValue(1.0 if on else 0.0)
        self.an.start()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        off, on = QColor(255, 255, 255, 50), QColor(HOT)
        t = self._p
        col = QColor(int(off.red() + (on.red() - off.red()) * t), int(off.green() + (on.green() - off.green()) * t),
                     int(off.blue() + (on.blue() - off.blue()) * t), int(off.alpha() + (255 - off.alpha()) * t))
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawRoundedRect(self.rect().adjusted(1, 3, -1, -3), 10, 10)
        p.setBrush(QColor("white"))
        p.drawEllipse(QPointF(14 + 18 * t, 13), 9, 9)


# ------------------------------------------------------------------ bubble canvas
class BubbleCanvas(QWidget):
    selected, opened, back = Signal(str), Signal(str), Signal()

    def __init__(self):
        super().__init__()
        self.items, self.sel, self.hover = [], None, None
        self.ox = self.oy = self.vx = self.vy = 0.0
        self.dragging, self.moved, self.last, self.samples = False, 0.0, None, []
        self.scale, self.alpha, self.focus, self.intro, self.anim = 1.0, 1.0, QPointF(), None, None
        self.msg = "Scanning..."
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setCursor(Qt.OpenHandCursor)
        self.timer = QTimer(self, interval=8)
        self.timer.timeout.connect(self.step)
        self.clock = time.perf_counter()

    # ----- animated zoom between folders
    def animate(self, kind, focus, done):
        if self.anim:
            return
        if REDUCED_MOTION:
            self.intro = None
            done()
            return
        self.focus = focus or QPointF(self.width() / 2, self.height() / 2)
        a = QVariantAnimation(self, duration=260, startValue=0.0, endValue=1.0)
        a.setEasingCurve(QEasingCurve.InCubic)

        def upd(t):
            self.scale = 1 + 2.6 * t if kind == "in" else 1 - 0.18 * t
            self.alpha = 1 - t
            self.update()

        def fin():
            self.anim, self.scale, self.alpha, self.intro = None, 1.0, 1.0, kind
            self.items = []
            self.update()
            done()

        a.valueChanged.connect(upd)
        a.finished.connect(fin)
        self.anim = a
        a.start()

    def play_intro(self, kind):
        self.focus = QPointF(self.width() / 2, self.height() / 2)
        a = QVariantAnimation(self, duration=340, startValue=0.0, endValue=1.0)
        a.setEasingCurve(QEasingCurve.OutCubic)

        def upd(t):
            self.scale = 0.55 + 0.45 * t if kind == "in" else 1.25 - 0.25 * t if kind == "out" else 0.94 + 0.06 * t
            self.alpha = t
            self.update()

        def fin():
            self.anim, self.scale, self.alpha = None, 1.0, 1.0
            self.update()

        a.valueChanged.connect(upd)
        a.finished.connect(fin)
        self.anim = a
        a.start()

    def focus_of(self, path):
        for it in self.items:
            if it["path"] == path:
                return QPointF(self.width() / 2 + self.ox + it["x"], self.height() / 2 + self.oy + it["y"])
        return None

    # ----- layout: tangent-candidate circle packing (fast)
    def set_items(self, data):
        data = sorted(data, key=lambda d: -d["size"])[:40]
        mx = max((d["size"] for d in data), default=1) or 1
        placed = []
        for d in data:
            r = 26 + 120 * math.sqrt(d["size"] / mx)
            x = y = 0.0
            if placed:
                cands = []
                for q in placed:
                    dist = q["r"] + r + 8
                    for a in range(0, 360, 20):
                        cx, cy = q["x"] + dist * math.cos(math.radians(a)), q["y"] + dist * math.sin(math.radians(a))
                        cands.append((cx * cx + cy * cy, cx, cy))
                cands.sort()
                for _, cx, cy in cands:
                    if all(math.hypot(cx - q["x"], cy - q["y"]) > r + q["r"] + 7.9 for q in placed):
                        x, y = cx, cy
                        break
                else:
                    x, y = max(q["x"] + q["r"] for q in placed) + r + 8, 0.0
            placed.append({**d, "r": r, "x": x, "y": y})
        self.items, self.sel = placed, None
        self.ox = self.oy = self.vx = self.vy = 0.0
        if data and not REDUCED_MOTION:
            kind, self.intro = self.intro or "fade", None
            self.play_intro(kind)
        self.kick()

    def kick(self):
        self.clock = time.perf_counter()
        if not self.timer.isActive():
            self.timer.start()

    def bounds(self, a):
        if not self.items:
            return 0, 0
        mn = min(i[a] - i["r"] for i in self.items)
        mxv = max(i[a] + i["r"] for i in self.items)
        view = self.width() if a == "x" else self.height()
        hi, lo = 40 - view / 2 - mn, view / 2 - 40 - mxv
        if lo > hi:
            lo = hi = -(mn + mxv) / 2
        return lo, hi

    def step(self):
        now = time.perf_counter()
        dt = min(now - self.clock, 0.032)
        self.clock = now
        if self.dragging:
            return
        busy = False
        for axis in ("x", "y"):
            x, v = (self.ox, self.vx) if axis == "x" else (self.oy, self.vy)
            lo, hi = self.bounds(axis)
            tgt = lo if x < lo else hi if x > hi else None
            if REDUCED_MOTION:
                x, v = min(max(x, lo), hi), 0.0
            elif tgt is not None:
                v += (-SPRING_K * (x - tgt) - SPRING_C * v) * dt
            else:
                v *= math.exp(-3.5 * dt)
            x += v * dt
            if abs(v) < 4 and (tgt is None or abs(x - tgt) < 0.3):
                v = 0.0
                if tgt is not None:
                    x = tgt
            else:
                busy = True
            if axis == "x":
                self.ox, self.vx = x, v
            else:
                self.oy, self.vy = x, v
        self.update()
        if not busy:
            self.timer.stop()

    def item_at(self, pos):
        wx, wy = pos.x() - self.ox - self.width() / 2, pos.y() - self.oy - self.height() / 2
        for it in reversed(self.items):
            if math.hypot(wx - it["x"], wy - it["y"]) <= it["r"]:
                return it
        return None

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setOpacity(self.alpha)
        if not self.items:
            p.setPen(QColor(255, 255, 255, 150))
            p.drawText(self.rect(), Qt.AlignCenter, self.msg)
            return
        p.translate(self.focus)
        p.scale(self.scale, self.scale)
        p.translate(-self.focus)
        p.translate(self.ox + self.width() / 2, self.oy + self.height() / 2)
        for it in self.items:
            r, c = it["r"], QPointF(it["x"], it["y"])
            base = QColor(PINK if it["is_dir"] else "#8A5BB0")
            g = QRadialGradient(c - QPointF(r * .3, r * .35), r * 1.25)
            g.setColorAt(0, QColor(255, 255, 255, 95))
            g.setColorAt(.5, QColor(base.red(), base.green(), base.blue(), 85))
            g.setColorAt(1, QColor(base.red(), base.green(), base.blue(), 175))
            sel, hov = it["path"] == self.sel, it is self.hover
            p.setBrush(QBrush(g))
            p.setPen(QPen(QColor(255, 255, 255, 235 if sel else 140 if hov else 70), 2.5 if sel else 1.2))
            p.drawEllipse(c, r, r)
            if r > 34:
                pm = icon("folder-fill" if it["is_dir"] else "file", "#ffd3e3").pixmap(int(r * .6), int(r * .6))
                p.drawPixmap(int(c.x() - pm.width() / 2), int(c.y() - r * .55), pm)
            if r > 40:
                f = QFont("Segoe UI", 9, QFont.DemiBold)
                p.setFont(f)
                p.setPen(QColor("white"))
                name = QFontMetrics(f).elidedText(it["name"], Qt.ElideMiddle, int(r * 1.5))
                p.drawText(QRectF(c.x() - r, c.y() + r * .12, 2 * r, 18), Qt.AlignCenter, name)
                p.setPen(QColor(255, 255, 255, 190))
                p.drawText(QRectF(c.x() - r, c.y() + r * .12 + 16, 2 * r, 18), Qt.AlignCenter, fmt(it["size"]))

    # ----- pointer input
    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton or self.anim:
            return
        self.setFocus()
        self.dragging, self.moved, self.last = True, 0.0, e.position()
        self.vx = self.vy = 0.0
        self.samples = [(time.perf_counter(), e.position().x(), e.position().y())]
        self.setCursor(Qt.ClosedHandCursor)
        self.kick()

    def mouseMoveEvent(self, e):
        if self.dragging:
            d = e.position() - self.last
            self.last = e.position()
            self.ox += d.x()
            self.oy += d.y()
            self.moved += abs(d.x()) + abs(d.y())
            now = time.perf_counter()
            self.samples = [s for s in self.samples if now - s[0] < .1] + [(now, e.position().x(), e.position().y())]
            self.update()
        else:
            h = self.item_at(e.position())
            if h is not self.hover:
                self.hover = h
                self.update()

    def mouseReleaseEvent(self, e):
        if not self.dragging:
            return
        self.dragging = False
        self.setCursor(Qt.OpenHandCursor)
        if self.moved < 4:
            it = self.item_at(e.position())
            self.sel = it["path"] if it else None
            self.selected.emit(self.sel or "")
        elif len(self.samples) > 1:
            t0, x0, y0 = self.samples[0]
            t1, x1, y1 = self.samples[-1]
            dt = max(t1 - t0, 1e-3)
            vx, vy = (x1 - x0) / dt, (y1 - y0) / dt
            if math.hypot(vx, vy) > FLICK_MIN and not REDUCED_MOTION:
                self.vx, self.vy = vx, vy
        self.kick()
        self.update()

    def mouseDoubleClickEvent(self, e):
        it = self.item_at(e.position())
        if it and it["is_dir"] and not self.anim:
            self.opened.emit(it["path"])

    def wheelEvent(self, e):
        pd, ad = e.pixelDelta(), e.angleDelta()
        dx, dy = (pd.x(), pd.y()) if not pd.isNull() else (ad.x() * .5, ad.y() * .5)
        if e.modifiers() & Qt.ShiftModifier and dx == 0:
            dx, dy = dy, 0
        self.ox += dx
        self.oy += dy
        self.vx = self.vy = 0
        self.kick()
        self.update()

    def keyPressEvent(self, e):
        k = e.key()
        if k == Qt.Key_Escape:
            self.back.emit()
        elif k in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down):
            s = 900 if k in (Qt.Key_Left, Qt.Key_Up) else -900
            if k in (Qt.Key_Left, Qt.Key_Right):
                self.vx += s
            else:
                self.vy += s
            self.kick()
        else:
            super().keyPressEvent(e)


# ------------------------------------------------------------------ pages
class FilesPage(QWidget):
    def __init__(self):
        super().__init__()
        self.path, self.worker, self.data, self.sel = HOME, None, [], ""
        lay = QVBoxLayout(self)
        lay.addWidget(Header("Space Lens", "Drag, scroll or flick the bubbles. Double-click a folder to zoom in, Esc to zoom out."))
        bar = QHBoxLayout()
        self.up = QPushButton(icon("arrow-up"), "")
        self.up.clicked.connect(self.go_up)
        self.drives = QComboBox()
        for d in psutil.disk_partitions():
            self.drives.addItem(d.mountpoint)
        self.drives.activated.connect(lambda _: self.load(self.drives.currentText()))
        self.home = QPushButton(icon("house"), "")
        self.home.clicked.connect(lambda: self.load(HOME))
        self.refresh_btn = QPushButton(icon("arrow-clockwise"), "")
        self.refresh_btn.setToolTip("Rescan this folder")
        self.refresh_btn.clicked.connect(self.rescan)
        self.crumb = ElidedLabel("", Qt.ElideMiddle)
        self.crumb.setObjectName("sub")
        self.bub_btn = QPushButton(icon("circles-three"), " Bubbles")
        self.list_btn = QPushButton(icon("list-bullets"), " List")
        for b in (self.bub_btn, self.list_btn):
            b.setCheckable(True)
            b.setObjectName("seg")
        self.bub_btn.setChecked(True)
        self.bub_btn.clicked.connect(lambda: self.set_view(0))
        self.list_btn.clicked.connect(lambda: self.set_view(1))
        for w in (self.up, self.home, self.refresh_btn, self.drives):
            bar.addWidget(w)
        bar.addWidget(self.crumb, 1)
        bar.addWidget(self.bub_btn)
        bar.addWidget(self.list_btn)
        lay.addLayout(bar)

        self.stack = QStackedWidget()
        self.canvas = BubbleCanvas()
        self.canvas.selected.connect(self.on_select)
        self.canvas.opened.connect(self.dive)
        self.canvas.back.connect(self.go_up)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Name", "Size", "Type", "Modified"])
        self.tree.setRootIsDecorated(False)
        self.tree.setSortingEnabled(True)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.itemSelectionChanged.connect(lambda: self.on_select(
            self.tree.selectedItems()[0].data(0, Qt.UserRole) if self.tree.selectedItems() else ""))
        self.tree.itemDoubleClicked.connect(lambda it, _: os.path.isdir(it.data(0, Qt.UserRole)) and self.load(it.data(0, Qt.UserRole)))
        self.stack.addWidget(self.canvas)
        self.stack.addWidget(self.tree)
        lay.addWidget(self.stack, 1)

        foot = QHBoxLayout()
        self.info = ElidedLabel("No item selected", Qt.ElideMiddle)
        self.info.setObjectName("sub")
        self.reveal = QPushButton(icon("folder-open"), " Show in Explorer")
        self.reveal.clicked.connect(lambda: self.sel and subprocess.Popen(["explorer", "/select,", os.path.normpath(self.sel)]))
        self.trash = QPushButton(icon("trash"), " Move to Recycle Bin")
        self.trash.setObjectName("danger")
        self.trash.clicked.connect(self.delete)
        foot.addWidget(self.info, 1)
        foot.addWidget(self.reveal)
        foot.addWidget(self.trash)
        lay.addLayout(foot)
        self.load(HOME)

    def shutdown(self):
        if self.worker:
            self.worker.stop()
            self.worker.wait(1500)

    def set_view(self, i):
        self.stack.setCurrentIndex(i)
        self.bub_btn.setChecked(i == 0)
        self.list_btn.setChecked(i == 1)

    def dive(self, path):
        if self.stack.currentIndex() == 0:
            self.canvas.animate("in", self.canvas.focus_of(path), lambda: self.load(path))
        else:
            self.load(path)

    def go_up(self):
        parent = os.path.dirname(self.path.rstrip("\\/"))
        if not parent or parent == self.path or self.canvas.anim:
            return
        if self.stack.currentIndex() == 0:
            self.canvas.animate("out", None, lambda: self.load(parent))
        else:
            self.load(parent)

    def load(self, path):
        self.shutdown()
        self.path, self.data = path, []
        self.crumb.setText(path)
        self.tree.clear()
        self.canvas.msg = "Scanning..."
        self.canvas.set_items([])
        self.on_select("")
        w = DirScanner(path)
        self.worker = w
        w.item.connect(lambda d, w=w: self.worker is w and self.add_item(d))
        w.progress.connect(lambda n, w=w: self.worker is w and self.show_progress(n))
        w.finished.connect(lambda w=w: self.worker is w and self.canvas.set_items(self.data))
        w.start()

    def show_progress(self, n):
        self.canvas.msg = f"Scanning... {n:,} folders"
        self.canvas.update()

    def rescan(self):
        for k in [k for k in SIZE_CACHE if k.startswith(self.path)]:
            del SIZE_CACHE[k]
        self.load(self.path)

    def add_item(self, d):
        self.data.append(d)
        it = QTreeWidgetItem([d["name"], fmt(d["size"]), "Folder" if d["is_dir"] else "File",
                              datetime.fromtimestamp(d["mtime"]).strftime("%Y-%m-%d %H:%M")])
        it.setData(0, Qt.UserRole, d["path"])
        it.setIcon(0, icon("folder-fill" if d["is_dir"] else "file", "#ffd3e3"))
        it.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
        self.tree.addTopLevelItem(it)

    def on_select(self, p):
        self.sel = p
        prot = bool(p) and is_protected(p)
        self.trash.setEnabled(bool(p) and not prot)
        self.reveal.setEnabled(bool(p))
        d = next((x for x in self.data if x["path"] == p), None)
        self.info.setText("No item selected" if not p else
                          f"{p}  -  {fmt(d['size']) if d else ''}" + ("   (protected)" if prot else ""))

    def delete(self):
        if not self.sel or is_protected(self.sel):
            return
        if QMessageBox.question(self, "Recycle Bin", f"Move to Recycle Bin?\n\n{self.sel}") == QMessageBox.Yes:
            try:
                send2trash(self.sel)
            except Exception as ex:
                QMessageBox.warning(self, "Could not remove", str(ex))
            SIZE_CACHE.clear()
            self.load(self.path)


class CleanPage(QWidget):
    def __init__(self):
        super().__init__()
        self.sizes, self.checks, self.labels, self.ready = {}, {}, {}, False
        outer = QVBoxLayout(self)
        host = QWidget()
        host.setObjectName("clear")
        lay = QVBoxLayout(host)
        lay.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scrollable(host), 1)
        lay.addWidget(Header("Smart Cleanup", "Safe-to-remove caches and temp files. Nothing in Windows system folders is touched."))
        for k, c in JUNK.items():
            card = Glass()
            row = QHBoxLayout(card)
            cb = QCheckBox()
            cb.setChecked(True)
            ic = QLabel()
            ic.setPixmap(icon(c["icon"], "#ffd3e3").pixmap(24, 24))
            txt = QLabel(f"<b>{c['title']}</b><br><span style='color:#d9b6d0;font-size:11px'>{c['sub']}</span>")
            sz = QLabel("-")
            sz.setObjectName("num")
            for w, s in ((cb, 0), (ic, 0), (txt, 1), (sz, 0)):
                row.addWidget(w, s)
            lay.addWidget(card)
            self.checks[k], self.labels[k] = cb, sz
        self.chk_rp = QCheckBox("Create a restore point before cleaning (needs Administrator)")
        self.chk_rp.setChecked(is_admin())
        lay.addWidget(self.chk_rp)
        lay.addStretch()
        self.status = QLabel("Press Scan to find reclaimable space.")
        self.status.setObjectName("sub")
        self.status.setAlignment(Qt.AlignCenter)
        self.btn = RoundButton("Scan")
        self.btn.clicked.connect(self.on_click)
        self.status.setWordWrap(True)
        outer.addWidget(self.status)
        outer.addWidget(self.btn, 0, Qt.AlignHCenter)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.btn.set_diameter(84 if self.height() < 640 else 120)

    def shutdown(self):
        w = getattr(self, "worker", None)
        if w:
            w.wait(2000)

    def on_click(self):
        if not self.ready:
            self.btn.set_busy(True)
            self.status.setText("Scanning...")
            self.sizes = {}
            self.worker = JunkScanner(JUNK)
            self.worker.result.connect(self.got)
            self.worker.finished.connect(self.scanned)
            self.worker.start()
        else:
            self.begin_clean()

    def begin_clean(self):
        if not self.chk_rp.isChecked():
            self.do_clean()
            return
        self.btn.set_busy(True)
        self.status.setText("Creating a restore point (can take a minute)...")
        self.rp = RestoreWorker()
        self.rp.done.connect(self.after_rp)
        self.rp.start()

    def after_rp(self, ok, msg):
        self.btn.set_busy(False)
        if not ok and QMessageBox.question(self, "Restore point", f"{msg}\n\nClean anyway?") != QMessageBox.Yes:
            self.status.setText("Cleanup cancelled.")
            return
        self.do_clean()

    def do_clean(self):
        freed = sum(sum(clean_target(t) for t in JUNK[k]["targets"]) for k, cb in self.checks.items() if cb.isChecked())
        self.status.setText(f"Done - {fmt(freed)} freed. Files in use were skipped.")
        self.ready = False
        self.btn.setText("Scan")
        for l in self.labels.values():
            l.setText("-")

    def got(self, k, n):
        self.sizes[k] = n
        self.labels[k].setText(fmt(n))

    def scanned(self):
        self.btn.set_busy(False)
        self.ready = True
        self.btn.setText("Clean")
        self.status.setText(f"{fmt(sum(self.sizes.values()))} can be reclaimed")


def rv(k, n, d=""):
    try:
        return winreg.QueryValueEx(k, n)[0]
    except OSError:
        return d


def est_kb(v):
    """Registry EstimatedSize is a 32-bit KB value; some installers store junk or a signed number."""
    b = (int(v or 0) & 0xFFFFFFFF) * 1024
    return b if b < (1 << 40) else 0


def read_apps():
    apps, seen = [], set()
    unin = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    for hive, flag in ((winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY), (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
                       (winreg.HKEY_CURRENT_USER, 0)):
        try:
            key = winreg.OpenKey(hive, unin, 0, winreg.KEY_READ | flag)
        except OSError:
            continue
        for i in range(winreg.QueryInfoKey(key)[0]):
            try:
                kn = winreg.EnumKey(key, i)
                k = winreg.OpenKey(key, kn)
            except OSError:
                continue
            name, cmd = rv(k, "DisplayName"), rv(k, "UninstallString")
            if not name or not cmd or name in seen or rv(k, "SystemComponent") == 1 or rv(k, "ParentKeyName"):
                continue
            seen.add(name)
            ico = parse_icon(rv(k, "DisplayIcon"))
            appdir = ""
            for c in (str(rv(k, "InstallLocation")).strip('" '), os.path.dirname(ico) if ico else "",
                      os.path.dirname(parse_exe(cmd))):
                if c and os.path.isdir(c) and not bad_dir(c):
                    appdir = c
                    break
            iconpath = ico if os.path.isfile(ico or "") else parse_exe(cmd)
            locstr = str(rv(k, "InstallLocation")).strip('" ')
            exe = parse_exe(cmd)
            broken = bool((exe and not os.path.exists(exe) and "msiexec" not in cmd.lower())
                          or (locstr and not os.path.isdir(locstr) and not appdir))
            apps.append(dict(id=len(apps), name=name, ver=str(rv(k, "DisplayVersion")), pub=str(rv(k, "Publisher")),
                             cmd=cmd, dir=appdir, est=est_kb(rv(k, "EstimatedSize", 0)),
                             size=None, icon=file_icon(iconpath), exe=exe, iconpath=iconpath, loc=locstr,
                             reg=(hive, unin + "\\" + kn, flag), broken=broken))
    return sorted(apps, key=lambda a: a["name"].lower())


def key_values(hive, sub, flag):
    out = {}
    try:
        k = winreg.OpenKey(hive, sub, 0, winreg.KEY_READ | flag)
        for i in range(winreg.QueryInfoKey(k)[1]):
            n, v, t = winreg.EnumValue(k, i)
            out[n] = [v if isinstance(v, (int, str)) else repr(v), t]
    except OSError:
        pass
    return out


def log_removed(name, sub, vals):
    """Keep a record of every registry entry we delete (best-effort, for reference)."""
    try:
        os.makedirs(SETTINGS_DIR, exist_ok=True)
        f = os.path.join(SETTINGS_DIR, "removed_entries.json")
        data = []
        if os.path.isfile(f):
            with open(f, encoding="utf-8") as fh:
                data = json.load(fh)
        data.append(dict(app=name, key=sub, values=vals, time=datetime.now().isoformat(timespec="seconds")))
        with open(f, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1)
    except Exception:
        pass


class AppRow(QWidget):
    def __init__(self, a):
        super().__init__()
        r = QHBoxLayout(self)
        r.setContentsMargins(6, 2, 8, 2)
        ic = QLabel()
        ic.setPixmap(a["icon"].pixmap(28, 28))
        ic.setFixedSize(30, 30)
        self.size = QLabel()
        self.size.setObjectName("num")
        self.size.setMinimumWidth(84)
        self.size.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        r.addWidget(ic)
        r.addWidget(ElidedLabel(a["name"]), 1)
        if a["broken"]:
            t = QLabel("Not found")
            t.setObjectName("warn")
            r.addWidget(t)
        r.addWidget(self.size)
        self.set_size(a["size"])

    def set_size(self, s):
        self.size.setText("..." if s is None else fmt(s) if s else "-")


class AppsPage(QWidget):
    def __init__(self):
        super().__init__()
        self.apps, self.view, self.rows = read_apps(), [], {}
        lay = QHBoxLayout(self)
        left = QVBoxLayout()
        top = QHBoxLayout()
        self.search = QLineEdit(placeholderText="Search apps")
        self.search.textChanged.connect(self.fill)
        self.sort = QComboBox()
        self.sort.addItems(["Name", "Size"])
        self.sort.currentIndexChanged.connect(self.fill)
        top.addWidget(self.search, 1)
        top.addWidget(self.sort)
        self.flt = QComboBox()
        self.flt.addItems(["All apps", "Not found on this PC", "Hidden"])
        self.flt.currentIndexChanged.connect(self.fill)
        self.count = QLabel()
        self.count.setObjectName("sub")
        self.lst = QListWidget()
        self.lst.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.lst.currentRowChanged.connect(self.show_app)
        self.lst.setContextMenuPolicy(Qt.CustomContextMenu)
        self.lst.customContextMenuRequested.connect(self.menu)
        left.addLayout(top)
        left.addWidget(self.flt)
        left.addWidget(self.lst)
        left.addWidget(self.count)
        right = QVBoxLayout()
        right.addWidget(Header("Applications", "Real disk usage per app. Find ghost entries, open locations, tidy the list."))
        self.card = Glass()
        cl = QVBoxLayout(self.card)
        head = QHBoxLayout()
        self.big = QLabel()
        self.title = ElidedLabel("Select an app")
        self.title.setObjectName("h2")
        self.meta = ElidedLabel()
        self.meta.setObjectName("sub")
        self.path_lbl = ElidedLabel("", Qt.ElideMiddle)
        self.path_lbl.setObjectName("sub")
        self.warn_lbl = ElidedLabel()
        self.warn_lbl.setObjectName("warn")
        self.warn_lbl.hide()
        col = QVBoxLayout()
        for w in (self.title, self.meta, self.path_lbl, self.warn_lbl):
            col.addWidget(w)
        head.addWidget(self.big)
        head.addLayout(col, 1)
        self.total = QLabel()
        self.total.setObjectName("big")
        head.addWidget(self.total)
        cl.addLayout(head)
        cl.addWidget(QLabel("Leftover folders found:"))
        self.left_list = QListWidget()
        cl.addWidget(self.left_list)
        right.addWidget(self.card, 1)
        r1, r2 = QHBoxLayout(), QHBoxLayout()
        self.loc_btn = QPushButton(icon("folder-open"), " Open location")
        self.loc_btn.clicked.connect(self.open_loc)
        self.hide_btn = QPushButton(icon("eye-slash"), " Hide from list")
        self.hide_btn.clicked.connect(self.toggle_hide)
        self.rm_entry = QPushButton(icon("trash"), " Remove broken entry")
        self.rm_entry.clicked.connect(self.remove_entry)
        self.rm_left = QPushButton(icon("broom"), " Remove checked leftovers")
        self.rm_left.clicked.connect(self.remove_leftovers)
        self.un = QPushButton(icon("trash"), " Uninstall")
        self.un.setObjectName("danger")
        self.un.clicked.connect(self.uninstall)
        for b in (self.loc_btn, self.hide_btn, self.rm_entry):
            r1.addWidget(b)
        r1.addStretch()
        r2.addStretch()
        r2.addWidget(self.rm_left)
        r2.addWidget(self.un)
        right.addLayout(r1)
        right.addLayout(r2)
        lay.addLayout(left, 3)
        lay.addLayout(right, 4)
        self.fill()
        self.sizer = AppSizer(self.apps)
        self.sizer.done.connect(self.got_size)
        self.sizer.start()

    def shutdown(self):
        self.sizer.stop()
        self.sizer.wait(2000)

    def got_size(self, i, size):
        a = next((a for a in self.apps if a["id"] == i), None)
        if a is None:
            return
        a["size"] = size
        if i in self.rows:
            self.rows[i].set_size(size)

    def fill(self):
        q, mode, hidden = self.search.text().lower(), self.flt.currentIndex(), SETTINGS["hidden"]
        self.view = [a for a in self.apps if q in a["name"].lower() and (
            (a["name"] in hidden) if mode == 2 else (a["name"] not in hidden and (mode == 0 or a["broken"])))]
        if self.sort.currentIndex() == 1:
            self.view.sort(key=lambda a: -(a["size"] or a["est"]))
        self.lst.clear()
        self.rows = {}
        for a in self.view:
            it = QListWidgetItem()
            it.setSizeHint(QSize(0, 42))
            self.lst.addItem(it)
            w = AppRow(a)
            self.rows[a["id"]] = w
            self.lst.setItemWidget(it, w)
        nb = sum(1 for a in self.apps if a["broken"] and a["name"] not in hidden)
        self.count.setText(f"{len(self.view)} shown  -  {nb} not found on this PC  -  {len(hidden)} hidden")

    def cur(self):
        r = self.lst.currentRow()
        return self.view[r] if 0 <= r < len(self.view) else None

    def menu(self, pos):
        it = self.lst.itemAt(pos)
        if not it:
            return
        self.lst.setCurrentItem(it)
        a = self.cur()
        m = QMenu(self)
        m.addAction("Open file location", self.open_loc)
        m.addAction("Restore to list" if a["name"] in SETTINGS["hidden"] else "Hide from list", self.toggle_hide)
        if a["broken"]:
            m.addAction("Remove broken entry", self.remove_entry)
        m.addAction("Uninstall", self.uninstall)
        m.exec(self.lst.mapToGlobal(pos))

    def show_app(self):
        a = self.cur()
        self.left_list.clear()
        self.rm_entry.setEnabled(bool(a and a["broken"]))
        self.warn_lbl.setVisible(bool(a and a["broken"]))
        self.loc_btn.setEnabled(bool(a))
        self.hide_btn.setEnabled(bool(a))
        if not a:
            return
        self.hide_btn.setText(" Restore to list" if a["name"] in SETTINGS["hidden"] else " Hide from list")
        self.big.setPixmap(a["icon"].pixmap(48, 48))
        self.title.setText(a["name"])
        self.meta.setText(f"{a['pub'] or 'Unknown publisher'}" + (f"  -  v{a['ver']}" if a["ver"] else ""))
        self.path_lbl.setText(a["dir"] or a["loc"] or "Location unknown")
        self.warn_lbl.setText("Not found on this PC: its files or uninstaller are missing." if a["broken"] else "")
        self.warn_lbl.setVisible(bool(a["broken"]))
        data = 0
        names = {a["name"], re.sub(r"[\s\d.\-]+$", "", a["name"])}
        for base in (ROAMING, LOCAL):
            for n in names:
                p = os.path.join(base, n)
                if base and n and os.path.isdir(p):
                    s = dir_size(p)
                    data += s
                    it = QListWidgetItem(f"{p}   ({fmt(s)})")
                    it.setData(Qt.UserRole, p)
                    it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                    it.setCheckState(Qt.Unchecked)
                    self.left_list.addItem(it)
        app = a["size"] if a["size"] is not None else a["est"]
        self.total.setText(fmt(app + data) if app + data else "size unknown")

    def open_loc(self):
        a = self.cur()
        if not a:
            return
        if a["dir"] and os.path.isdir(a["dir"]):
            os.startfile(a["dir"])
            return
        for f in (a["exe"], a["iconpath"]):
            if f and os.path.isfile(f):
                subprocess.Popen(["explorer", "/select,", os.path.normpath(f)])
                return
        guess = a["loc"] or (os.path.dirname(a["exe"]) if a["exe"] else "")
        while guess and not os.path.isdir(guess) and os.path.dirname(guess) != guess:
            guess = os.path.dirname(guess)
        if guess and os.path.isdir(guess):
            if QMessageBox.question(self, "Folder not found", f"This app's folder no longer exists.\nOpen the nearest folder that does?\n\n{guess}") == QMessageBox.Yes:
                os.startfile(guess)
        else:
            QMessageBox.information(self, "Location unknown", "Windows has no install location recorded for this app.")

    def toggle_hide(self):
        a = self.cur()
        if not a:
            return
        h = SETTINGS["hidden"]
        h.remove(a["name"]) if a["name"] in h else h.append(a["name"])
        save_settings()
        self.fill()

    def remove_entry(self):
        a = self.cur()
        if not a or not a["broken"]:
            return
        if QMessageBox.question(self, "Remove broken entry",
                                f"Remove the stale '{a['name']}' entry from Windows' installed-apps list?\n\n"
                                "No files are deleted. A record of the entry is saved in your Purge OS settings folder.") != QMessageBox.Yes:
            return
        hive, sub, flag = a["reg"]
        try:
            vals = key_values(hive, sub, flag)
            winreg.DeleteKeyEx(hive, sub, flag, 0)
        except PermissionError:
            QMessageBox.information(self, "Administrator needed", "This entry is machine-wide. Run the app as Administrator to remove it, or use 'Hide from list' instead.")
            return
        except OSError as ex:
            QMessageBox.warning(self, "Could not remove", str(ex))
            return
        log_removed(a["name"], sub, vals)
        self.apps.remove(a)
        self.fill()

    def uninstall(self):
        a = self.cur()
        if a and QMessageBox.question(self, "Uninstall", f"Run the uninstaller for {a['name']}?") == QMessageBox.Yes:
            subprocess.Popen(a["cmd"], shell=True)

    def remove_leftovers(self):
        for i in range(self.left_list.count()):
            it = self.left_list.item(i)
            if it.checkState() == Qt.Checked and not is_protected(it.data(Qt.UserRole)):
                try:
                    send2trash(it.data(Qt.UserRole))
                except Exception:
                    pass
        self.show_app()


# ----- startup optimizer
RUNKEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPR = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved"
SOURCES = [(winreg.HKEY_CURRENT_USER, RUNKEY, APPR + r"\Run", "User"),
           (winreg.HKEY_LOCAL_MACHINE, RUNKEY, APPR + r"\Run", "All users"),
           (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Run", APPR + r"\Run32", "All users (32-bit)")]


def read_startup():
    out = []
    for hive, run, appr, src in SOURCES:
        try:
            key = winreg.OpenKey(hive, run)
        except OSError:
            continue
        i = 0
        while True:
            try:
                name, val, _ = winreg.EnumValue(key, i)
            except OSError:
                break
            i += 1
            on = True
            try:
                data = winreg.QueryValueEx(winreg.OpenKey(hive, appr), name)[0]
                on = not (data[0] & 1)
            except OSError:
                pass
            out.append(dict(name=name, cmd=str(val), hive=hive, appr=appr, src=src, on=on))
    return out


def set_startup(item, on):
    k = winreg.CreateKeyEx(item["hive"], item["appr"], 0, winreg.KEY_SET_VALUE)
    winreg.SetValueEx(k, item["name"], 0, winreg.REG_BINARY, (b"\x02" if on else b"\x03") + b"\x00" * 11)


class StartupPage(QWidget):
    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(Header("Startup Optimizer", "Turn off apps that launch when you sign in. Nothing is deleted - switch them back any time."), 1)
        self.count = QLabel()
        self.count.setObjectName("num")
        rb = QPushButton(icon("arrow-clockwise"), " Refresh")
        rb.clicked.connect(self.reload)
        top.addWidget(self.count)
        top.addWidget(rb)
        lay.addLayout(top)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        lay.addWidget(self.scroll, 1)
        self.reload()

    def reload(self):
        self.items = read_startup()
        host = QWidget()
        host.setObjectName("clear")
        v = QVBoxLayout(host)
        for it in self.items:
            card = Glass()
            r = QHBoxLayout(card)
            ic = QLabel()
            ic.setPixmap(file_icon(parse_exe(it["cmd"]), "rocket-launch").pixmap(28, 28))
            cmd = it["cmd"] if len(it["cmd"]) < 80 else it["cmd"][:77] + "..."
            txt = QLabel(f"<b>{it['name']}</b><br><span style='color:#d9b6d0;font-size:11px'>{cmd}</span>")
            tag = QLabel(it["src"])
            tag.setObjectName("tag")
            sw = Switch(it["on"])
            sw.toggled.connect(lambda on, it=it, sw=sw: self.toggle(it, on, sw))
            for w, s in ((ic, 0), (txt, 1), (tag, 0), (sw, 0)):
                r.addWidget(w, s)
            v.addWidget(card)
        if not self.items:
            v.addWidget(QLabel("No startup entries found."))
        v.addStretch()
        self.scroll.setWidget(host)
        self.update_count()

    def update_count(self):
        self.count.setText(f"{sum(i['on'] for i in self.items)} of {len(self.items)} enabled")

    def toggle(self, it, on, sw):
        try:
            set_startup(it, on)
            it["on"] = on
        except OSError:
            sw.blockSignals(True)
            sw.setChecked(not on)
            sw.blockSignals(False)
            sw.go(not on)
            QMessageBox.information(self, "Administrator needed", "Changing all-users startup items needs Administrator rights. Run the app as Administrator and try again.")
        self.update_count()


# ----- duplicate finder
class DupPage(QWidget):
    def __init__(self):
        super().__init__()
        self.root, self.worker, self.busy = os.path.join(HOME, "Downloads"), None, False
        lay = QVBoxLayout(self)
        lay.addWidget(Header("Duplicate Finder", "Finds byte-identical files. The oldest copy in each group is kept by default."))
        bar = QHBoxLayout()
        self.pick = QPushButton(icon("folder-plus"), " Choose folder")
        self.pick.clicked.connect(self.choose)
        self.where = ElidedLabel(self.root, Qt.ElideMiddle)
        self.where.setObjectName("sub")
        self.minsize = QComboBox()
        for lbl, val in (("Over 100 KB", 100 << 10), ("Over 1 MB", 1 << 20), ("Over 10 MB", 10 << 20), ("Over 100 MB", 100 << 20)):
            self.minsize.addItem(lbl, val)
        self.minsize.setCurrentIndex(1)
        self.go = QPushButton(icon("magnifying-glass"), " Scan")
        self.go.setObjectName("primary")
        self.go.clicked.connect(self.scan)
        bar.addWidget(self.pick)
        bar.addWidget(self.where, 1)
        bar.addWidget(self.minsize)
        bar.addWidget(self.go)
        lay.addLayout(bar)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["File", "Size", "Modified"])
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.itemChanged.connect(self.recalc)
        self.tree.itemDoubleClicked.connect(lambda it, _: it.parent() and subprocess.Popen(["explorer", "/select,", os.path.normpath(it.data(0, Qt.UserRole))]))
        lay.addWidget(self.tree, 1)
        foot = QHBoxLayout()
        self.info = ElidedLabel("Choose a folder and press Scan.", Qt.ElideMiddle)
        self.info.setObjectName("sub")
        self.rm = QPushButton(icon("trash"), " Move checked to Recycle Bin")
        self.rm.setObjectName("danger")
        self.rm.clicked.connect(self.remove)
        foot.addWidget(self.info, 1)
        foot.addWidget(self.rm)
        lay.addLayout(foot)

    def shutdown(self):
        if self.worker:
            self.worker.stop()
            self.worker.wait(2000)

    def choose(self):
        d = QFileDialog.getExistingDirectory(self, "Scan folder", self.root)
        if d:
            self.root = os.path.normpath(d)
            self.where.setText(self.root)

    def scan(self):
        if self.busy:
            self.worker.stop()
            return
        self.tree.clear()
        self.busy = True
        self.go.setText(" Stop")
        self.worker = DupScanner(self.root, self.minsize.currentData())
        self.worker.status.connect(self.info.setText)
        self.worker.found.connect(self.show_groups)
        self.worker.finished.connect(self.finished)
        self.worker.start()

    def finished(self):
        self.busy = False
        self.go.setText(" Scan")

    def show_groups(self, groups):
        self.tree.blockSignals(True)
        for size, paths in sorted(groups, key=lambda g: -g[0] * (len(g[1]) - 1)):
            paths = sorted(paths, key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0)
            par = QTreeWidgetItem([f"{len(paths)} identical files", f"{fmt(size)} each", f"Reclaim {fmt(size * (len(paths) - 1))}"])
            par.setData(1, Qt.UserRole, size)
            par.setIcon(0, icon("copy", "#ffd3e3"))
            self.tree.addTopLevelItem(par)
            for n, p in enumerate(paths):
                try:
                    m = datetime.fromtimestamp(os.path.getmtime(p)).strftime("%Y-%m-%d %H:%M")
                except OSError:
                    m = ""
                ch = QTreeWidgetItem([p, fmt(size), m])
                ch.setData(0, Qt.UserRole, p)
                ch.setFlags(ch.flags() | Qt.ItemIsUserCheckable)
                ch.setCheckState(0, Qt.Unchecked if n == 0 else Qt.Checked)
                par.addChild(ch)
            par.setExpanded(True)
        self.tree.blockSignals(False)
        self.recalc()

    def recalc(self, *_):
        n = tot = 0
        for i in range(self.tree.topLevelItemCount()):
            par = self.tree.topLevelItem(i)
            for j in range(par.childCount()):
                if par.child(j).checkState(0) == Qt.Checked:
                    n += 1
                    tot += par.data(1, Qt.UserRole)
        self.info.setText(f"{self.tree.topLevelItemCount()} groups  -  {n} files checked  -  {fmt(tot)} can be reclaimed")

    def remove(self):
        todo = []
        for i in range(self.tree.topLevelItemCount()):
            par = self.tree.topLevelItem(i)
            kids = [par.child(j) for j in range(par.childCount())]
            checked = [k for k in kids if k.checkState(0) == Qt.Checked]
            if checked and len(checked) < len(kids):  # always keep at least one copy
                todo += [k.data(0, Qt.UserRole) for k in checked if not is_protected(k.data(0, Qt.UserRole))]
        if not todo or QMessageBox.question(self, "Recycle Bin", f"Move {len(todo)} files to the Recycle Bin?") != QMessageBox.Yes:
            return
        for p in todo:
            try:
                send2trash(p)
            except Exception:
                pass
        self.scan()


def trim_memory():
    """Ask Windows to trim the working set of every process we may touch (safe; pages return on demand)."""
    k32, ps = ctypes.windll.kernel32, ctypes.windll.psapi
    k32.OpenProcess.restype = ctypes.c_void_p
    n = 0
    for p in psutil.process_iter(["pid"]):
        h = k32.OpenProcess(0x0500, False, p.info["pid"])  # SET_QUOTA | QUERY_INFORMATION
        if h:
            if ps.EmptyWorkingSet(ctypes.c_void_p(h)):
                n += 1
            k32.CloseHandle(ctypes.c_void_p(h))
    return n


class Sampler(QThread):
    """Collects all metrics off the UI thread once per second."""
    sample = Signal(dict)

    def __init__(self):
        super().__init__()
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        psutil.cpu_percent(percpu=True)
        net0, dio0, t0 = psutil.net_io_counters(), psutil.disk_io_counters(), time.time()
        smi, ncpu, tick, parts = shutil.which("nvidia-smi"), psutil.cpu_count() or 1, 0, []
        while not self._stop:
            for _ in range(10):
                if self._stop:
                    return
                self.msleep(100)
            now = time.time()
            dt, t0 = max(now - t0, 0.1), now
            cores, mem = psutil.cpu_percent(percpu=True), psutil.virtual_memory()
            net, dio = psutil.net_io_counters(), psutil.disk_io_counters()
            freq = psutil.cpu_freq()
            s = dict(cores=cores, cpu=sum(cores) / max(len(cores), 1), freq=freq.current if freq else 0,
                     phys=psutil.cpu_count(logical=False) or ncpu, logical=ncpu,
                     mem=(mem.percent, mem.used, mem.total, mem.available),
                     down=(net.bytes_recv - net0.bytes_recv) / dt, up=(net.bytes_sent - net0.bytes_sent) / dt,
                     dr=(dio.read_bytes - dio0.read_bytes) / dt if dio and dio0 else 0,
                     dw=(dio.write_bytes - dio0.write_bytes) / dt if dio and dio0 else 0,
                     uptime=now - psutil.boot_time(), gpu=None)
            net0, dio0 = net, dio
            if tick % 5 == 0:
                parts = []
                for pt in psutil.disk_partitions():
                    if "cdrom" in pt.opts or not pt.fstype:
                        continue
                    try:
                        u = psutil.disk_usage(pt.mountpoint)
                        parts.append((pt.mountpoint, u.used, u.total, u.percent))
                    except OSError:
                        pass
            tick += 1
            s["parts"] = parts
            b = psutil.sensors_battery()
            s["bat"] = (b.percent, b.power_plugged, b.secsleft) if b else None
            procs = []
            for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_info"]):
                i = p.info
                if i["pid"] == 0 or not i["memory_info"]:
                    continue
                procs.append((i["name"] or "?", i["pid"], (i["cpu_percent"] or 0) / ncpu, i["memory_info"].rss))
            procs.sort(key=lambda r: (-r[2], -r[3]))
            s["procs"] = procs[:12]
            if smi:
                try:
                    o = subprocess.run([smi, "--query-gpu=name,utilization.gpu,temperature.gpu,memory.used,memory.total",
                                        "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=3,
                                       creationflags=0x08000000).stdout.strip().split("\n")[0].split(",")
                    s["gpu"] = (o[0].strip(), float(o[1]), float(o[2]), float(o[3]), float(o[4]))
                except Exception:
                    pass
            self.sample.emit(s)


class Spark(QWidget):
    def __init__(self, maxv=100.0, auto=False, n=60):
        super().__init__()
        self.data, self.maxv, self.auto = deque([0.0] * n, maxlen=n), maxv, auto
        self.setMinimumHeight(64)

    def push(self, v):
        self.data.append(v)
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h, n = self.width(), self.height(), len(self.data)
        top = max(max(self.data) * 1.25, 1024.0) if self.auto else self.maxv
        pts = [QPointF(i * (w - 2) / (n - 1) + 1, h - 3 - min(v, top) / top * (h - 8)) for i, v in enumerate(self.data)]
        area = QPainterPath(QPointF(1, h))
        for pt in pts:
            area.lineTo(pt)
        area.lineTo(QPointF(w - 1, h))
        area.closeSubpath()
        g = QLinearGradient(0, 0, 0, h)
        g.setColorAt(0, QColor(224, 53, 111, 150))
        g.setColorAt(1, QColor(224, 53, 111, 8))
        p.fillPath(area, QBrush(g))
        line = QPainterPath(pts[0])
        for pt in pts[1:]:
            line.lineTo(pt)
        p.setPen(QPen(QColor(HOT), 2))
        p.setBrush(Qt.NoBrush)
        p.drawPath(line)


class Ring(QWidget):
    def __init__(self):
        super().__init__()
        self.v, self.label = 100.0, ""
        self.setFixedSize(130, 130)

    def set(self, v, label):
        self.v, self.label = v, label
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(10, 10, 110, 110)
        pen = QPen(QColor(255, 255, 255, 40), 10)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.drawArc(r, 0, 360 * 16)
        pen.setColor(QColor(HOT))
        p.setPen(pen)
        p.drawArc(r, 90 * 16, -int(360 * 16 * self.v / 100))
        p.setPen(QColor("white"))
        p.setFont(QFont("Segoe UI", 28, QFont.Light))
        p.drawText(QRectF(0, 30, 130, 44), Qt.AlignCenter, f"{self.v:.0f}")
        p.setFont(QFont("Segoe UI", 9))
        p.setPen(QColor(255, 255, 255, 190))
        p.drawText(QRectF(0, 72, 130, 22), Qt.AlignCenter, self.label)


class CoreBars(QWidget):
    def __init__(self):
        super().__init__()
        self.vals = []
        self.setFixedHeight(44)

    def paintEvent(self, _):
        n = len(self.vals)
        if not n:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        gap, h = 3, self.height()
        bw = (self.width() - gap * (n - 1)) / n
        for i, v in enumerate(self.vals):
            x, hh = i * (bw + gap), max(3.0, h * v / 100)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 28))
            p.drawRoundedRect(QRectF(x, 0, bw, h), 3, 3)
            p.setBrush(QColor(HOT))
            p.drawRoundedRect(QRectF(x, h - hh, bw, hh), 3, 3)


class StatusPage(QWidget):
    def __init__(self):
        super().__init__()
        outer = QVBoxLayout(self)
        outer.addWidget(Header("Performance", "Live system metrics, refreshed every second."))
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.NoFrame)
        outer.addWidget(sc, 1)
        host = QWidget()
        host.setObjectName("clear")
        grid = QGridLayout(host)
        grid.setSpacing(14)
        sc.setWidget(host)

        # health
        c, v, _ = self.card("Health", "heartbeat")
        row = QHBoxLayout()
        self.ring = Ring()
        self.health_txt = QLabel()
        self.health_txt.setObjectName("sub")
        self.health_txt.setWordWrap(True)
        row.addWidget(self.ring)
        row.addWidget(self.health_txt, 1)
        v.addLayout(row)
        grid.addWidget(c, 0, 0)
        # cpu
        c, v, _ = self.card("CPU", "cpu")
        self.cpu_big, self.cpu_sub = QLabel("-"), QLabel()
        self.cpu_big.setObjectName("big")
        self.cpu_sub.setObjectName("sub")
        self.cpu_spark, self.cores = Spark(), CoreBars()
        for w in (self.cpu_big, self.cpu_sub, self.cpu_spark, self.cores):
            v.addWidget(w)
        grid.addWidget(c, 0, 1)
        # memory
        c, v, h = self.card("Memory", "memory")
        self.mem_big, self.mem_sub, self.purge_lbl = QLabel("-"), QLabel(), QLabel()
        self.mem_big.setObjectName("big")
        self.mem_sub.setObjectName("sub")
        self.purge_lbl.setObjectName("sub")
        self.mem_spark = Spark()
        pb = QPushButton(icon("broom"), " Free up RAM")
        pb.setObjectName("primary")
        pb.clicked.connect(self.purge)
        h.addWidget(pb)
        for w in (self.mem_big, self.mem_sub, self.mem_spark, self.purge_lbl):
            v.addWidget(w)
        grid.addWidget(c, 1, 0)
        # disk
        c, v, _ = self.card("Disks", "hard-drives")
        self.disk_box, self.disk_rows = QVBoxLayout(), {}
        self.io_lbl = QLabel()
        self.io_lbl.setObjectName("sub")
        self.io_spark = Spark(auto=True)
        v.addLayout(self.disk_box)
        v.addWidget(self.io_lbl)
        v.addWidget(self.io_spark)
        grid.addWidget(c, 1, 1)
        # network
        c, v, _ = self.card("Network", "wifi-high")
        self.net_big, self.net_sub = QLabel("-"), QLabel()
        self.net_big.setObjectName("big")
        self.net_sub.setObjectName("sub")
        self.net_spark = Spark(auto=True)
        for w in (self.net_big, self.net_sub, self.net_spark):
            v.addWidget(w)
        grid.addWidget(c, 2, 0)
        # battery
        c, v, _ = self.card("Battery", "battery-full")
        self.bat_big, self.bat_sub = QLabel("-"), QLabel()
        self.bat_big.setObjectName("big")
        self.bat_sub.setObjectName("sub")
        self.bat_bar = QProgressBar()
        self.bat_bar.setTextVisible(False)
        self.bat_bar.setFixedHeight(8)
        for w in (self.bat_big, self.bat_sub, self.bat_bar):
            v.addWidget(w)
        v.addStretch()
        grid.addWidget(c, 2, 1)
        # gpu (only shown when nvidia-smi answers)
        self.gpu_card, v, _ = self.card("GPU", "graphics-card")
        self.gpu_big, self.gpu_sub = QLabel("-"), QLabel()
        self.gpu_big.setObjectName("big")
        self.gpu_sub.setObjectName("sub")
        self.gpu_spark = Spark()
        for w in (self.gpu_big, self.gpu_sub, self.gpu_spark):
            v.addWidget(w)
        self.gpu_card.hide()
        grid.addWidget(self.gpu_card, 3, 0, 1, 2)
        # processes
        c, v, _ = self.card("Top processes", "list-checks")
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Name", "PID", "CPU", "Memory"])
        self.tree.setRootIsDecorated(False)
        self.tree.setMinimumHeight(330)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        v.addWidget(self.tree)
        grid.addWidget(c, 4, 0, 1, 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

        self.sampler = Sampler()
        self.sampler.sample.connect(self.update_all)
        self.sampler.start()

    def card(self, title, ic):
        c = Glass()
        v = QVBoxLayout(c)
        h = QHBoxLayout()
        l, t = QLabel(), QLabel(title)
        l.setPixmap(icon(ic, "#ffd3e3").pixmap(20, 20))
        t.setObjectName("h3")
        h.addWidget(l)
        h.addWidget(t)
        h.addStretch()
        v.addLayout(h)
        return c, v, h

    def shutdown(self):
        self.sampler.stop()
        self.sampler.wait(3000)

    def purge(self):
        before = psutil.virtual_memory().available
        n = trim_memory()
        self.purge_lbl.setText(f"Trimmed {n} processes...")
        QTimer.singleShot(800, lambda: self.purge_lbl.setText(
            f"Freed about {fmt(max(0, psutil.virtual_memory().available - before))}. Windows refills this on demand, so the gain is temporary."))

    def update_all(self, s):
        cpu, (mp, mu, mt, ma) = s["cpu"], s["mem"]
        self.cpu_big.setText(f"{cpu:.1f}%")
        self.cpu_sub.setText(f"{s['phys']} cores / {s['logical']} threads  -  {s['freq'] / 1000:.2f} GHz")
        self.cpu_spark.push(cpu)
        self.cores.vals = s["cores"]
        self.cores.update()
        self.mem_big.setText(f"{mp:.0f}%")
        self.mem_sub.setText(f"{fmt(mu)} used of {fmt(mt)}  -  {fmt(ma)} available")
        self.mem_spark.push(mp)
        sysdisk = next((p for p in s["parts"] if p[0].upper().startswith("C")), s["parts"][0] if s["parts"] else None)
        dpct = sysdisk[3] if sysdisk else 0
        score = max(0, min(100, 100 - max(0, cpu - 50) * .4 - max(0, mp - 60) * .6 - max(0, dpct - 80) * 1.0))
        self.ring.set(score, "Excellent" if score >= 85 else "Good" if score >= 65 else "Fair" if score >= 40 else "Needs attention")
        up = s["uptime"]
        self.health_txt.setText(f"Up {int(up // 3600)}h {int(up % 3600 // 60)}m\nCPU {cpu:.0f}%  -  RAM {mp:.0f}%  -  Disk {dpct:.0f}%\n"
                                "Score is a simple load estimate, not a diagnosis.")
        for mount, used, total, pct in s["parts"]:
            if mount not in self.disk_rows:
                r = QHBoxLayout()
                name, bar, txt = QLabel(mount), QProgressBar(), QLabel()
                bar.setTextVisible(False)
                bar.setFixedHeight(8)
                txt.setObjectName("num")
                txt.setMinimumWidth(130)
                txt.setAlignment(Qt.AlignRight)
                name.setMinimumWidth(40)
                for w, st in ((name, 0), (bar, 1), (txt, 0)):
                    r.addWidget(w, st)
                self.disk_box.addLayout(r)
                self.disk_rows[mount] = (bar, txt)
            bar, txt = self.disk_rows[mount]
            bar.setValue(int(pct))
            txt.setText(f"{fmt(total - used)} free")
        self.io_lbl.setText(f"Read {fmt(s['dr'])}/s    Write {fmt(s['dw'])}/s")
        self.io_spark.push(s["dr"] + s["dw"])
        self.net_big.setText(f"{fmt(s['down'])}/s")
        self.net_sub.setText(f"Download     Upload {fmt(s['up'])}/s")
        self.net_spark.push(s["down"])
        b = s["bat"]
        if b:
            self.bat_big.setText(f"{b[0]:.0f}%")
            left = f"  -  {int(b[2] // 3600)}h {int(b[2] % 3600 // 60)}m left" if (not b[1] and b[2] > 0) else ""
            self.bat_sub.setText(("Plugged in" if b[1] else "On battery") + left)
            self.bat_bar.setValue(int(b[0]))
        else:
            self.bat_big.setText("-")
            self.bat_sub.setText("No battery detected")
        g = s["gpu"]
        if g:
            self.gpu_card.show()
            self.gpu_big.setText(f"{g[1]:.0f}%")
            self.gpu_sub.setText(f"{g[0]}  -  {g[2]:.0f} C  -  {g[3]:.0f} / {g[4]:.0f} MB VRAM")
            self.gpu_spark.push(g[1])
        self.tree.clear()
        for name, pid, c, rss in s["procs"]:
            it = QTreeWidgetItem([name, str(pid), f"{c:.1f}%", fmt(rss)])
            it.setTextAlignment(2, Qt.AlignRight | Qt.AlignVCenter)
            it.setTextAlignment(3, Qt.AlignRight | Qt.AlignVCenter)
            self.tree.addTopLevelItem(it)


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_admin():
    try:
        argv = sys.argv[1:] if getattr(sys, "frozen", False) else sys.argv
        args = " ".join(f'"{a}"' for a in argv)
        return ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, args, None, 1) > 32
    except Exception:
        return False


def autostart_cmd():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --tray'
    exe = sys.executable
    pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.isfile(pyw):
        exe = pyw
    return f'"{exe}" "{os.path.abspath(__file__)}" --tray'


def set_autostart(on):
    k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUNKEY, 0, winreg.KEY_SET_VALUE)
    if on:
        winreg.SetValueEx(k, "PurgeOS", 0, winreg.REG_SZ, autostart_cmd())
    else:
        try:
            winreg.DeleteValue(k, "PurgeOS")
        except OSError:
            pass


class SHQUERYRBINFO(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("cbSize", ctypes.c_ulong), ("i64Size", ctypes.c_longlong), ("i64NumItems", ctypes.c_longlong)]


def recycle_info():
    info = SHQUERYRBINFO()
    info.cbSize = ctypes.sizeof(info)
    if ctypes.windll.shell32.SHQueryRecycleBinW(None, ctypes.byref(info)) == 0:
        return info.i64Size, info.i64NumItems
    return 0, 0


def empty_recycle():
    return ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, 0x7) == 0  # no confirm / progress / sound


def flush_dns():
    r = subprocess.run(["ipconfig", "/flushdns"], capture_output=True, text=True, creationflags=0x08000000)
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def browser_targets():
    out = {}
    for name, rel, proc in (("Chrome", r"Google\Chrome\User Data\Default", "chrome.exe"),
                            ("Edge", r"Microsoft\Edge\User Data\Default", "msedge.exe"),
                            ("Brave", r"BraveSoftware\Brave-Browser\User Data\Default", "brave.exe")):
        base = os.path.join(LOCAL, rel)
        if not os.path.isdir(base):
            continue
        j = lambda *p, base=base: [os.path.join(base, x) for x in p]
        out[name] = dict(proc=proc, parts={
            "Cache": j("Cache", "Code Cache", "GPUCache", r"Service Worker\CacheStorage"),
            "Cookies": j(r"Network\Cookies", r"Network\Cookies-journal"),
            "History": j("History", "History-journal", "Visited Links", "Top Sites")})
    cache = glob.glob(os.path.join(LOCAL, r"Mozilla\Firefox\Profiles\*\cache2"))
    cook = glob.glob(os.path.join(ROAMING, r"Mozilla\Firefox\Profiles\*\cookies.sqlite"))
    if cache or cook:  # Firefox history lives in places.sqlite together with bookmarks, so it is never offered
        out["Firefox"] = dict(proc="firefox.exe", parts={"Cache": cache, "Cookies": cook})
    return out


def make_card(title, ic):
    c = Glass()
    v = QVBoxLayout(c)
    h = QHBoxLayout()
    l, t = QLabel(), QLabel(title)
    l.setPixmap(icon(ic, "#ffd3e3").pixmap(20, 20))
    t.setObjectName("h3")
    h.addWidget(l)
    h.addWidget(t)
    h.addStretch()
    v.addLayout(h)
    return c, v, h


def age_text(ts):
    d = (time.time() - ts) / 86400
    return "today" if d < 1 else f"{d:.0f} days" if d < 60 else f"{d / 30:.0f} months" if d < 730 else f"{d / 365:.1f} years"


class SortItem(QTreeWidgetItem):
    """Tree row that sorts by a numeric/lowercase key stored in UserRole+1 instead of display text."""

    def __lt__(self, other):
        c = self.treeWidget().sortColumn()
        a, b = self.data(c, Qt.UserRole + 1), other.data(c, Qt.UserRole + 1)
        return (a < b) if a is not None and b is not None else super().__lt__(other)


class RestoreWorker(QThread):
    done = Signal(bool, str)

    def run(self):
        if not is_admin():
            self.done.emit(False, "Creating a restore point needs Administrator rights (Settings > Restart as administrator).")
            return
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-Command",
                                "Checkpoint-Computer -Description 'Purge OS' -RestorePointType MODIFY_SETTINGS -ErrorAction Stop"],
                               capture_output=True, text=True, timeout=240, creationflags=0x08000000)
            if r.returncode == 0:
                self.done.emit(True, "Restore point requested. Windows may skip it if one was already made in the last 24 hours.")
            else:
                first = ((r.stderr or r.stdout).strip().splitlines() or ["unknown error"])[0]
                self.done.emit(False, f"Windows could not create it: {first}  (System Protection may be switched off for this drive.)")
        except Exception as ex:
            self.done.emit(False, str(ex))


class AutoCleaner(QThread):
    done = Signal(int)

    def run(self):
        freed = 0
        for k in ("temp", "browser", "thumbs"):  # same safe categories as the Cleanup tab, minus Windows Temp
            for t in JUNK[k]["targets"]:
                freed += clean_target(t)
        self.done.emit(freed)


def scan_big(d, minsize):
    big, subs = [], []
    try:
        with os.scandir(d) as it:
            for e in it:
                try:
                    st = e.stat(follow_symlinks=False)
                    if reparse(st):
                        continue
                    if e.is_dir(follow_symlinks=False):
                        if e.name.lower() not in ("$recycle.bin", "system volume information") and not is_protected(e.path):
                            subs.append(e.path)
                    elif st.st_size >= minsize:
                        big.append((st.st_size, e.path, st.st_mtime))
                except OSError:
                    pass
    except OSError:
        pass
    return big, subs


class BigScanner(QThread):
    found, progress = Signal(list), Signal(int)

    def __init__(self, root, minsize):
        super().__init__()
        self.root, self.min, self._stop = root, minsize, False

    def stop(self):
        self._stop = True

    def run(self):
        pool, q = ThreadPoolExecutor(WORKERS), queue.Queue()
        results, active, count = [], 1, 0
        pool.submit(scan_big, self.root, self.min).add_done_callback(q.put)
        try:
            while active > 0 and not self._stop:
                try:
                    fut = q.get(timeout=0.2)
                except queue.Empty:
                    continue
                active -= 1
                try:
                    big, subs = fut.result()
                except Exception:
                    continue
                results += big
                for s in subs:
                    pool.submit(scan_big, s, self.min).add_done_callback(q.put)
                active += len(subs)
                count += 1
                if count % 80 == 0:
                    self.progress.emit(count)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        if not self._stop:
            results.sort(reverse=True)
            self.found.emit(results[:500])


class LargePage(QWidget):
    def __init__(self):
        super().__init__()
        self.root, self.worker, self.busy = HOME, None, False
        lay = QVBoxLayout(self)
        lay.addWidget(Header("Large Files", "Find the biggest files in a folder or drive, then review and recycle them."))
        bar = QHBoxLayout()
        pick = QPushButton(icon("folder-plus"), " Choose folder")
        pick.clicked.connect(self.choose)
        self.drives = QComboBox()
        self.drives.addItem("Drive...")
        for d in psutil.disk_partitions():
            self.drives.addItem(d.mountpoint)
        self.drives.activated.connect(self.pick_drive)
        self.where = ElidedLabel(self.root, Qt.ElideMiddle)
        self.where.setObjectName("sub")
        self.minsize = QComboBox()
        for lbl, val in (("Over 50 MB", 50 << 20), ("Over 100 MB", 100 << 20), ("Over 500 MB", 500 << 20), ("Over 1 GB", 1 << 30)):
            self.minsize.addItem(lbl, val)
        self.minsize.setCurrentIndex(1)
        self.go = QPushButton(icon("magnifying-glass"), " Scan")
        self.go.setObjectName("primary")
        self.go.clicked.connect(self.scan)
        for w, s in ((pick, 0), (self.drives, 0), (self.where, 1), (self.minsize, 0), (self.go, 0)):
            bar.addWidget(w, s)
        lay.addLayout(bar)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Name", "Size", "Age", "Folder"])
        self.tree.setRootIsDecorated(False)
        self.tree.setSelectionMode(QTreeWidget.ExtendedSelection)
        self.tree.setSortingEnabled(True)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.itemSelectionChanged.connect(self.update_info)
        self.tree.itemDoubleClicked.connect(lambda it, _: self.reveal())
        lay.addWidget(self.tree, 1)
        foot = QHBoxLayout()
        self.info = ElidedLabel("Choose a folder or drive and press Scan.", Qt.ElideMiddle)
        self.info.setObjectName("sub")
        rv_ = QPushButton(icon("folder-open"), " Open location")
        rv_.clicked.connect(self.reveal)
        self.rm = QPushButton(icon("trash"), " Move selected to Recycle Bin")
        self.rm.setObjectName("danger")
        self.rm.clicked.connect(self.remove)
        foot.addWidget(self.info, 1)
        foot.addWidget(rv_)
        foot.addWidget(self.rm)
        lay.addLayout(foot)

    def shutdown(self):
        if self.worker:
            self.worker.stop()
            self.worker.wait(2000)

    def choose(self):
        d = QFileDialog.getExistingDirectory(self, "Scan folder", self.root)
        if d:
            self.root = os.path.normpath(d)
            self.where.setText(self.root)

    def pick_drive(self, i):
        if i > 0:
            self.root = self.drives.itemText(i)
            self.where.setText(self.root)
            self.drives.setCurrentIndex(0)

    def scan(self):
        if self.busy:
            self.worker.stop()
            return
        self.tree.clear()
        self.busy, self.got = True, False
        self.go.setText(" Stop")
        w = BigScanner(self.root, self.minsize.currentData())
        self.worker = w
        w.progress.connect(lambda n: self.info.setText(f"Scanning... {n:,} folders"))
        w.found.connect(self.show_results)
        w.finished.connect(self.finished)
        w.start()

    def finished(self):
        self.busy = False
        self.go.setText(" Scan")
        if not self.got:
            self.info.setText("Scan stopped.")

    def show_results(self, rows):
        self.got = True
        self.tree.setSortingEnabled(False)
        for size, path, mtime in rows:
            folder, name = os.path.dirname(path), os.path.basename(path)
            it = SortItem([name, fmt(size), age_text(mtime), folder])
            it.setData(0, Qt.UserRole, path)
            it.setData(0, Qt.UserRole + 1, name.lower())
            it.setData(1, Qt.UserRole + 1, size)
            it.setData(2, Qt.UserRole + 1, time.time() - mtime)
            it.setData(3, Qt.UserRole + 1, folder.lower())
            it.setIcon(0, file_icon(path, "file"))
            it.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
            self.tree.addTopLevelItem(it)
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(1, Qt.DescendingOrder)
        self.info.setText(f"{len(rows)} files found  -  {fmt(sum(r[0] for r in rows))} in total" if rows else "No files that large here.")

    def update_info(self):
        sel = self.tree.selectedItems()
        if sel:
            self.info.setText(f"{len(sel)} selected  -  {fmt(sum(i.data(1, Qt.UserRole + 1) for i in sel))}")

    def reveal(self):
        sel = self.tree.selectedItems()
        if sel:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(sel[0].data(0, Qt.UserRole))])

    def remove(self):
        sel = [i for i in self.tree.selectedItems() if not is_protected(i.data(0, Qt.UserRole))]
        if not sel:
            return
        total = sum(i.data(1, Qt.UserRole + 1) for i in sel)
        if QMessageBox.question(self, "Recycle Bin", f"Move {len(sel)} file(s) ({fmt(total)}) to the Recycle Bin?") != QMessageBox.Yes:
            return
        for it in sel:
            try:
                send2trash(it.data(0, Qt.UserRole))
                self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(it))
            except Exception:
                pass
        SIZE_CACHE.clear()
        self.info.setText(f"Moved {len(sel)} file(s) to the Recycle Bin.")


class MaintPage(QWidget):
    def __init__(self):
        super().__init__()
        outer = QVBoxLayout(self)
        outer.addWidget(Header("Maintenance", "Quick housekeeping tasks. Anything that deletes asks first."))
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.NoFrame)
        outer.addWidget(sc, 1)
        host = QWidget()
        host.setObjectName("clear")
        v = QVBoxLayout(host)
        sc.setWidget(host)

        c, cv, ch = make_card("Recycle Bin", "trash")
        self.rb_lbl = QLabel()
        self.rb_lbl.setObjectName("sub")
        b = QPushButton(icon("trash"), " Empty Recycle Bin")
        b.setObjectName("danger")
        b.clicked.connect(self.empty_bin)
        ch.addWidget(b)
        cv.addWidget(self.rb_lbl)
        v.addWidget(c)

        c, cv, ch = make_card("DNS cache", "wifi-high")
        self.dns_lbl = QLabel("Clears cached website addresses. Can fix sites that will not load. May need Administrator.")
        self.dns_lbl.setObjectName("sub")
        self.dns_lbl.setWordWrap(True)
        b = QPushButton(icon("arrow-clockwise"), " Flush DNS cache")
        b.setObjectName("primary")
        b.clicked.connect(self.dns)
        ch.addWidget(b)
        cv.addWidget(self.dns_lbl)
        v.addWidget(c)

        c, cv, ch = make_card("System restore point", "heartbeat")
        self.rp_lbl = QLabel("Snapshot Windows settings so you can roll back if something goes wrong. Needs Administrator.")
        self.rp_lbl.setObjectName("sub")
        self.rp_lbl.setWordWrap(True)
        self.rp_btn = QPushButton(icon("heartbeat"), " Create restore point")
        self.rp_btn.setObjectName("primary")
        self.rp_btn.clicked.connect(self.make_rp)
        ch.addWidget(self.rp_btn)
        cv.addWidget(self.rp_lbl)
        v.addWidget(c)

        self.browsers, self.bchecks, self.cats = browser_targets(), {}, {}
        c, cv, ch = make_card("Browser data", "globe")
        bb = QPushButton(icon("broom"), " Clean selected")
        bb.setObjectName("primary")
        bb.clicked.connect(self.clean_browsers)
        ch.addWidget(bb)
        if not self.browsers:
            cv.addWidget(QLabel("No supported browsers found."))
        for name, info in self.browsers.items():
            row = QHBoxLayout()
            nm = QLabel(f"<b>{name}</b>")
            nm.setMinimumWidth(80)
            row.addWidget(nm)
            for part, targets in info["parts"].items():
                cb = QCheckBox(part)
                cb.setChecked(part == "Cache")
                key = f"{name}:{part}"
                self.bchecks[key] = (cb, part, targets)
                self.cats[key] = {"targets": targets}
                row.addWidget(cb)
            row.addStretch()
            cv.addLayout(row)
        note = QLabel("Default profile only. Cookies sign you out of websites; history cannot be restored. Close the browser first for best results.")
        note.setObjectName("sub")
        note.setWordWrap(True)
        cv.addWidget(note)
        v.addWidget(c)
        v.addStretch()
        self.sizer = self.rp = None
        self.scan_sizes()

    def shutdown(self):
        for w in (self.sizer, self.rp):
            if w:
                w.wait(3000)

    def showEvent(self, e):
        self.refresh_bin()
        super().showEvent(e)

    def refresh_bin(self):
        size, n = recycle_info()
        self.rb_lbl.setText(f"{n:,} items  -  {fmt(size)}")

    def empty_bin(self):
        size, n = recycle_info()
        if n == 0:
            QMessageBox.information(self, "Recycle Bin", "The Recycle Bin is already empty.")
            return
        if QMessageBox.question(self, "Empty Recycle Bin", f"Permanently delete {n:,} items ({fmt(size)})? This cannot be undone.") == QMessageBox.Yes:
            if not empty_recycle():
                QMessageBox.warning(self, "Recycle Bin", "Windows could not empty the Recycle Bin completely.")
            self.refresh_bin()

    def dns(self):
        ok, out = flush_dns()
        self.dns_lbl.setText("DNS cache flushed." if ok else "Windows refused (try Settings > Restart as administrator): " + out.replace("\n", " "))

    def make_rp(self):
        self.rp_btn.setEnabled(False)
        self.rp_lbl.setText("Creating restore point... this can take a minute.")
        self.rp = RestoreWorker()
        self.rp.done.connect(lambda ok, msg: (self.rp_btn.setEnabled(True), self.rp_lbl.setText(msg)))
        self.rp.start()

    def scan_sizes(self):
        self.sizer = JunkScanner(self.cats)
        self.sizer.result.connect(self.got_size)
        self.sizer.start()

    def got_size(self, key, n):
        cb, part, _ = self.bchecks[key]
        cb.setText(f"{part} ({fmt(n)})")

    def clean_browsers(self):
        chosen = [k for k, (cb, _, _) in self.bchecks.items() if cb.isChecked()]
        if not chosen:
            return
        names = {k.split(":")[0] for k in chosen}
        running = {(p.info["name"] or "").lower() for p in psutil.process_iter(["name"])}
        open_now = [n for n in names if self.browsers[n]["proc"] in running]
        risky = any(k.split(":")[1] in ("Cookies", "History") for k in chosen)
        msg = "Clean the selected browser data?"
        if risky:
            msg += "\n\nCookies sign you out of websites and history cannot be restored."
        if open_now:
            msg += f"\n\n{', '.join(open_now)} is open. Locked files will be skipped; close it first for a full clean."
        if QMessageBox.question(self, "Browser data", msg) != QMessageBox.Yes:
            return
        freed = sum(clean_target(t) for k in chosen for t in self.bchecks[k][2])
        QMessageBox.information(self, "Browser data", f"Freed {fmt(freed)}.")
        self.scan_sizes()


class MARGINS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_int) for n in ("left", "right", "top", "bottom")]


def set_backdrop(hwnd, acrylic):
    """Dark title bar always; Windows 11 acrylic blur behind the window when requested."""
    try:
        dwm, h = ctypes.windll.dwmapi, ctypes.c_void_p(hwnd)
        for attr, val in ((20, 1), (38, 3 if acrylic else 1)):
            v = ctypes.c_int(val)
            dwm.DwmSetWindowAttribute(h, attr, ctypes.byref(v), 4)
        m = MARGINS(*(([-1] if acrylic else [0]) * 4))
        dwm.DwmExtendFrameIntoClientArea(h, ctypes.byref(m))
    except Exception:
        pass


class SettingsPage(QWidget):
    def __init__(self, apply):
        super().__init__()
        self.apply = apply
        lay = QVBoxLayout(self)
        lay.addWidget(Header("Settings", "Personalise Purge OS. Changes apply instantly."))

        c, v = self.group("Window")
        self.sw_t = Switch(SETTINGS["transparent"])
        self.sw_t.toggled.connect(lambda on: self.set("transparent", on))
        v.addLayout(self.row("Transparent window", "See your desktop through the app. On by default.", self.sw_t))
        self.sl_o = self.slider(40, 100, SETTINGS["opacity"], "opacity")
        v.addLayout(self.row("Opacity", "Lower is more see-through.", self.sl_o))
        self.sw_b = Switch(SETTINGS["blur"])
        self.sw_b.toggled.connect(lambda on: self.set("blur", on))
        v.addLayout(self.row("Frosted blur (Windows 11)", "Experimental. If the window looks black or flickers, turn this off.", self.sw_b))
        lay.addWidget(c)

        c, v = self.group("Wallpaper")
        self.preview = QLabel()
        self.preview.setFixedSize(176, 99)
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setObjectName("tag")
        pick, clear = QPushButton(icon("image-square"), " Choose image..."), QPushButton(icon("trash"), " Remove")
        pick.clicked.connect(self.choose)
        clear.clicked.connect(self.clear_wall)
        r = QHBoxLayout()
        r.addWidget(self.preview)
        col = QVBoxLayout()
        col.addWidget(pick)
        col.addWidget(clear)
        col.addStretch()
        r.addLayout(col)
        r.addStretch()
        v.addLayout(r)
        self.sl_d = self.slider(0, 95, SETTINGS["dim"], "dim")
        v.addLayout(self.row("Wallpaper dimming", "Higher keeps text easier to read over bright images.", self.sl_d))
        lay.addWidget(c)

        c, v = self.group("Behaviour")
        self.sw_m = Switch(SETTINGS["reduce_motion"])
        self.sw_m.toggled.connect(self.motion)
        v.addLayout(self.row("Reduce motion", "Turns off zoom, spring and inertia animations.", self.sw_m))
        self.sw_tray = Switch(SETTINGS["tray"])
        self.sw_tray.toggled.connect(lambda on: self.set("tray", on))
        v.addLayout(self.row("Keep running in the tray", "Closing the window hides Purge OS instead of quitting.", self.sw_tray))
        self.sw_auto = Switch(SETTINGS["autostart"])
        self.sw_auto.toggled.connect(self.autostart)
        v.addLayout(self.row("Start with Windows", "Launches minimised to the tray when you sign in.", self.sw_auto))
        modes = ["off", "daily", "weekly"]
        self.cb_auto = QComboBox()
        self.cb_auto.addItems(["Off", "Daily", "Weekly"])
        self.cb_auto.setCurrentIndex(modes.index(SETTINGS["autoclean"]) if SETTINGS["autoclean"] in modes else 0)
        self.cb_auto.currentIndexChanged.connect(lambda i: self.set("autoclean", modes[i]))
        last = SETTINGS["last_autoclean"]
        lt = datetime.fromtimestamp(last).strftime("%Y-%m-%d %H:%M") if last else "never"
        v.addLayout(self.row("Automatic safe cleanup", f"Temp files, browser caches, thumbnails. Runs while Purge OS is open or in the tray. Last run: {lt}.", self.cb_auto))
        adm = QPushButton(icon("rocket-launch"), " Restart as administrator")
        adm.setEnabled(not is_admin())
        adm.clicked.connect(self.go_admin)
        v.addLayout(self.row("Administrator", f"Needed for restore points, Windows Temp and all-users startup items. Running as administrator: {'yes' if is_admin() else 'no'}.", adm))
        lay.addWidget(c)
        from PySide6 import __version__ as pyside_v
        c, v = self.group("About")
        v.addWidget(QLabel(f"<b>{APP_NAME}</b>  <span style='color:#ffd3e3'>version {APP_VERSION}</span>"))
        self.about = f"{APP_NAME} {APP_VERSION}  |  Python {platform.python_version()}  |  PySide6 {pyside_v}  |  Windows {platform.version()}"
        info = ElidedLabel(self.about, Qt.ElideRight)
        info.setObjectName("sub")
        v.addWidget(info)
        br = QHBoxLayout()
        ob = QPushButton(icon("folder-open"), " Open settings folder")
        ob.clicked.connect(lambda: (os.makedirs(SETTINGS_DIR, exist_ok=True), os.startfile(SETTINGS_DIR)))
        cb = QPushButton(icon("list-checks"), " Copy version info")
        cb.clicked.connect(lambda: QApplication.clipboard().setText(self.about))
        br.addWidget(ob)
        br.addWidget(cb)
        br.addStretch()
        v.addLayout(br)
        lay.addWidget(c)
        rb = QPushButton(icon("arrow-clockwise"), " Reset appearance to defaults")
        rb.clicked.connect(self.reset)
        lay.addWidget(rb, 0, Qt.AlignLeft)
        lay.addStretch()
        self.refresh_preview()

    def group(self, title):
        c = Glass()
        v = QVBoxLayout(c)
        t = QLabel(title)
        t.setObjectName("h3")
        v.addWidget(t)
        return c, v

    def row(self, title, sub, w):
        r = QHBoxLayout()
        txt = QLabel(f"<b>{title}</b><br><span style='color:#d9b6d0;font-size:11px'>{sub}</span>")
        r.addWidget(txt, 1)
        r.addWidget(w)
        return r

    def slider(self, lo, hi, val, key):
        s = QSlider(Qt.Horizontal)
        s.setRange(lo, hi)
        s.setValue(val)
        s.setFixedWidth(220)
        s.valueChanged.connect(lambda x: (SETTINGS.__setitem__(key, x), self.apply()))
        s.sliderReleased.connect(save_settings)
        return s

    def set(self, key, val):
        SETTINGS[key] = val
        save_settings()
        self.apply()

    def autostart(self, on):
        try:
            set_autostart(on)
        except OSError as ex:
            self.sw_auto.blockSignals(True)
            self.sw_auto.setChecked(not on)
            self.sw_auto.blockSignals(False)
            self.sw_auto.go(not on)
            QMessageBox.warning(self, "Start with Windows", str(ex))
            return
        self.set("autostart", on)

    def go_admin(self):
        if relaunch_admin():
            QApplication.instance().quit()
        else:
            QMessageBox.information(self, "Administrator", "Windows did not start an elevated copy (the prompt may have been cancelled).")

    def motion(self, on):
        global REDUCED_MOTION
        REDUCED_MOTION = on
        self.set("reduce_motion", on)

    def refresh_preview(self):
        pm = QPixmap(SETTINGS["wallpaper"]) if SETTINGS["wallpaper"] else QPixmap()
        if pm.isNull():
            self.preview.setPixmap(QPixmap())
            self.preview.setText("Default gradient")
        else:
            self.preview.setPixmap(pm.scaled(176, 99, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation))

    def choose(self):
        f, _ = QFileDialog.getOpenFileName(self, "Choose wallpaper", HOME, "Images (*.png *.jpg *.jpeg *.bmp *.webp)")
        if not f:
            return
        try:
            with open(f, "rb") as fh:
                data = fh.read()
            os.makedirs(SETTINGS_DIR, exist_ok=True)
            for old in glob.glob(os.path.join(SETTINGS_DIR, "wallpaper.*")):
                os.remove(old)
            dest = os.path.join(SETTINGS_DIR, "wallpaper" + os.path.splitext(f)[1].lower())
            with open(dest, "wb") as fh:
                fh.write(data)
        except OSError as ex:
            QMessageBox.warning(self, "Could not set wallpaper", str(ex))
            return
        self.set("wallpaper", dest)
        self.refresh_preview()

    def clear_wall(self):
        for old in glob.glob(os.path.join(SETTINGS_DIR, "wallpaper.*")):
            try:
                os.remove(old)
            except OSError:
                pass
        self.set("wallpaper", "")
        self.refresh_preview()

    def reset(self):
        global REDUCED_MOTION
        self.clear_wall()
        SETTINGS.update(DEFAULTS)
        REDUCED_MOTION = False
        for w, val in ((self.sw_t, SETTINGS["transparent"]), (self.sw_b, SETTINGS["blur"]), (self.sw_m, SETTINGS["reduce_motion"]),
                       (self.sl_o, SETTINGS["opacity"]), (self.sl_d, SETTINGS["dim"])):
            w.blockSignals(True)
            if isinstance(w, Switch):
                w.setChecked(val)
                w._p = 1.0 if val else 0.0
                w.update()
            else:
                w.setValue(val)
            w.blockSignals(False)
        save_settings()
        self.apply()


# ------------------------------------------------------------------ shell
QSS = """
* { font-family:'Segoe UI Variable','Segoe UI',Inter; color:white; font-size:13px; }
QLabel#h1 { font-size:34px; font-weight:300; } QLabel#h2 { font-size:22px; font-weight:400; }
QLabel#h3 { font-size:14px; font-weight:600; color:#ffd3e3; }
QLabel#big { font-size:26px; font-weight:600; color:#ffd3e3; }
QLabel#sub { color:rgba(255,255,255,.72); } QLabel#num { font-weight:600; color:#ffd3e3; }
QLabel#tag { background:rgba(255,255,255,.10); border-radius:8px; padding:3px 9px; color:rgba(255,255,255,.75); font-size:11px; }
QWidget#clear, QScrollArea { background:transparent; }
QFrame#glass { background:rgba(255,255,255,.08); border:1px solid rgba(255,255,255,.15); border-radius:14px; }
QFrame#side { background:rgba(255,255,255,.04); border-right:1px solid rgba(255,255,255,.12); }
QPushButton { background:rgba(255,255,255,.10); border:1px solid rgba(255,255,255,.18); border-radius:10px; padding:7px 14px; }
QPushButton:hover { background:rgba(255,255,255,.18); } QPushButton:disabled { color:rgba(255,255,255,.35); }
QPushButton#nav { text-align:left; padding:10px 14px; border:1px solid transparent; background:transparent; font-size:14px; }
QPushButton#nav:hover { background:rgba(255,255,255,.07); }
QPushButton#nav:checked { background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 rgba(224,53,111,.45),stop:1 rgba(155,59,108,.25)); border:1px solid rgba(255,160,200,.45); }
QPushButton#seg:checked, QPushButton#primary { background:rgba(224,53,111,.65); border-color:rgba(255,255,255,.4); }
QPushButton#danger { background:rgba(194,62,115,.55); } QPushButton#danger:hover { background:rgba(224,53,111,.75); }
QLineEdit, QComboBox, QListWidget, QTreeWidget { background:rgba(14,18,56,.50); border:1px solid rgba(255,255,255,.15); border-radius:10px; padding:6px; }
QListWidget::item:selected, QTreeWidget::item:selected { background:rgba(224,53,111,.30); border-radius:6px; }
QHeaderView::section { background:transparent; border:none; padding:6px; color:rgba(255,255,255,.7); }
QProgressBar { background:rgba(255,255,255,.12); border:none; border-radius:4px; }
QProgressBar::chunk { background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #9B3B6C,stop:1 #E0356F); border-radius:4px; }
QCheckBox::indicator, QTreeView::indicator, QListView::indicator { width:16px; height:16px; border-radius:5px; border:1px solid rgba(255,255,255,.45); background:rgba(255,255,255,.08); }
QCheckBox::indicator:checked, QTreeView::indicator:checked, QListView::indicator:checked { background:#E0356F; border-color:#ffd3e3; }
QScrollBar:vertical { background:transparent; width:10px; } QScrollBar::handle:vertical { background:rgba(255,255,255,.25); border-radius:5px; min-height:30px; }
QScrollBar::add-line, QScrollBar::sub-line { height:0; }
QComboBox QAbstractItemView { background:#2a2a66; }
QLabel#warn { background:rgba(224,53,111,.38); border-radius:8px; padding:2px 8px; font-size:11px; }
QSlider::groove:horizontal { height:6px; background:rgba(255,255,255,.18); border-radius:3px; }
QSlider::sub-page:horizontal { background:#E0356F; border-radius:3px; }
QSlider::handle:horizontal { background:white; width:16px; margin:-6px 0; border-radius:8px; }
QMenu { background:#2a2a66; border:1px solid rgba(255,255,255,.2); padding:6px; }
QMenu::item { padding:7px 24px; border-radius:6px; } QMenu::item:selected { background:rgba(224,53,111,.5); }
QLabel#ver { color:rgba(255,255,255,.55); font-size:11px; padding-left:6px; }
QLabel#brand { font-family:@DISPLAY; font-size:24px; font-weight:400; }
QLabel#h1 { font-family:@DISPLAY; font-size:36px; font-weight:400; }
QLabel#h3 { font-family:@DISPLAY; font-size:16px; font-weight:400; }
QPushButton#nav { font-family:@DISPLAY; font-size:15px; }
QPushButton#seg, QPushButton#primary, QPushButton#danger { font-family:@DISPLAY; font-size:13px; }
QLabel#h2 { font-family:'Segoe UI Variable','Segoe UI'; font-size:24px; font-weight:400; }
QLabel#big { font-family:'Segoe UI Variable','Segoe UI'; font-size:26px; font-weight:600; color:#ffd3e3; }
QLabel#num { font-family:'Segoe UI Variable','Segoe UI'; font-size:13px; font-weight:600; color:#ffd3e3; }
"""


class Main(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Purge OS")
        self.setMinimumSize(880, 520)
        geo = QApplication.primaryScreen().availableGeometry()  # excludes the taskbar
        self.resize(min(1180, geo.width() - 60), min(760, geo.height() - 70))
        self.move(geo.center() - self.rect().center())
        root = QWidget()
        self.setCentralWidget(root)
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        side = QFrame()
        side.setObjectName("side")
        side.setFixedWidth(230)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(14, 18, 14, 18)
        brand = QHBoxLayout()
        logo = QLabel()
        ip = os.path.join(ASSETS, "scan_button.png")
        if os.path.isfile(ip):
            logo.setPixmap(QPixmap(ip).scaled(36, 36, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        name = QLabel("Purge OS")
        name.setObjectName("brand")
        brand.addWidget(logo)
        brand.addWidget(name)
        brand.addStretch()
        sl.addLayout(brand)
        sl.addSpacing(16)
        self.stack, self.navs, self.pages = QStackedWidget(), [], []
        navhost = QWidget()
        navhost.setObjectName("clear")
        nav = QVBoxLayout(navhost)
        nav.setContentsMargins(0, 0, 0, 0)
        sl.addWidget(scrollable(navhost), 1)
        pages = (("Cleanup", "sparkle", CleanPage), ("Space Lens", "chart-donut", FilesPage),
                 ("Applications", "squares-four", AppsPage), ("Large Files", "file-magnifying-glass", LargePage),
                 ("Duplicates", "copy", DupPage), ("Maintenance", "wrench", MaintPage),
                 ("Startup", "rocket-launch", StartupPage), ("Performance", "gauge", StatusPage),
                 ("Settings", "gear", lambda: SettingsPage(self.apply_look)))
        for i, (name, ic, page) in enumerate(pages):
            b = QPushButton(icon(ic), "  " + name)
            b.setObjectName("nav")
            b.setCheckable(True)
            b.clicked.connect(lambda _=0, i=i: self.go(i))
            nav.addWidget(b)
            self.navs.append(b)
            w = page()
            w.setContentsMargins(24, 24, 24, 20)
            self.pages.append(w)
            self.stack.addWidget(scrollable(w))
        nav.addStretch()
        ver = QLabel(f"Version {APP_VERSION}")
        ver.setObjectName("ver")
        sl.addWidget(ver)
        h.addWidget(side)
        h.addWidget(self.stack, 1)
        self.wall_pm, self._wall, self._wall_key = None, None, None
        self.go(0)
        QTimer.singleShot(0, self.apply_look)
        self._quitting, self.auto_job = False, None
        self.tray = QSystemTrayIcon(QIcon(os.path.join(ASSETS, "scan_button.png")), self)
        menu = QMenu(self)
        menu.addAction("Open Purge OS", self.show_normal)
        menu.addAction("Run safe cleanup now", self.auto_clean_now)
        menu.addSeparator()
        menu.addAction("Quit", self.quit_app)
        self.tray.setContextMenu(menu)
        self.tray.setToolTip(APP_NAME)
        self.tray.activated.connect(lambda r: r == QSystemTrayIcon.Trigger and self.show_normal())
        self.tray.show()
        timer = QTimer(self, interval=600000)
        timer.timeout.connect(self.check_auto)
        timer.start()
        QTimer.singleShot(30000, self.check_auto)

    def go(self, i):
        self.stack.setCurrentIndex(i)
        for j, b in enumerate(self.navs):
            b.setChecked(j == i)

    def show_normal(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def quit_app(self):
        self._quitting = True
        self.close()

    def check_auto(self):
        mode = SETTINGS["autoclean"]
        if mode == "off" or self.auto_job:
            return
        if time.time() - SETTINGS["last_autoclean"] >= (86400 if mode == "daily" else 604800):
            self.auto_clean_now()

    def auto_clean_now(self):
        if self.auto_job:
            return
        self.auto_job = AutoCleaner()
        self.auto_job.done.connect(self.auto_done)
        self.auto_job.start()

    def auto_done(self, freed):
        self.auto_job = None
        SETTINGS["last_autoclean"] = time.time()
        save_settings()
        self.tray.showMessage(APP_NAME, f"Safe cleanup freed {fmt(freed)}.", QSystemTrayIcon.Information, 5000)

    def closeEvent(self, e):
        if SETTINGS["tray"] and not self._quitting and self.tray.isVisible():
            e.ignore()
            self.hide()
            self.tray.showMessage(APP_NAME, "Still running in the tray. Right-click the icon to quit.", QSystemTrayIcon.Information, 3000)
            return
        for w in self.pages:
            getattr(w, "shutdown", lambda: None)()
        if self.auto_job:
            self.auto_job.wait(8000)
        save_settings()
        self.tray.hide()
        super().closeEvent(e)
        QApplication.quit()

    def load_wall(self):
        path = SETTINGS.get("wallpaper") or ""
        pm = QPixmap(path) if path and os.path.isfile(path) else QPixmap()
        if not pm.isNull() and pm.width() > 2560:
            pm = pm.scaledToWidth(2560, Qt.SmoothTransformation)
        self.wall_pm, self._wall = (None if pm.isNull() else pm), None

    def apply_look(self):
        s = SETTINGS
        glass = bool(s["transparent"] and s["blur"])
        if self.testAttribute(Qt.WA_TranslucentBackground) != glass:
            self.setAttribute(Qt.WA_TranslucentBackground, glass)
            if self.isVisible():
                self.hide()
                self.show()
        self.setWindowOpacity(1.0 if glass or not s["transparent"] else s["opacity"] / 100)
        set_backdrop(int(self.winId()), glass)
        self.load_wall()
        self.update()

    def paintEvent(self, _):
        s = SETTINGS
        glass = bool(s["transparent"] and s["blur"])
        p = QPainter(self)
        if self.wall_pm:
            if self._wall is None or self._wall_key != self.size():
                self._wall = self.wall_pm.scaled(self.size(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                self._wall_key = self.size()
            p.drawPixmap((self.width() - self._wall.width()) // 2, (self.height() - self._wall.height()) // 2, self._wall)
            alpha = int(255 * s["dim"] / 100)
        else:
            alpha = int(255 * s["opacity"] / 100) if glass else 255
        g = QLinearGradient(0, 0, self.width(), self.height())
        for pos, col in ((0, NAVY), (.55, "#3E2F6C"), (1, "#7A3466")):
            c = QColor(col)
            c.setAlpha(alpha)
            g.setColorAt(pos, c)
        p.fillRect(self.rect(), g)
        r = QRadialGradient(self.width() * .85, self.height() * 1.0, self.width() * .55)
        r.setColorAt(0, QColor(224, 53, 111, int(90 * alpha / 255)))
        r.setColorAt(1, QColor(0, 0, 0, 0))
        p.fillRect(self.rect(), r)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)  # the tray keeps the app alive; Main.closeEvent quits explicitly
    DISPLAY_FONT = load_display_font()
    if not DISPLAY_FONT:
        print("No font file found in assets/fonts - using Segoe UI for now.")
    app.setStyleSheet(QSS.replace("@DISPLAY", f"'{DISPLAY_FONT}'" if DISPLAY_FONT else "'Segoe UI Variable','Segoe UI'"))
    icon_path = os.path.join(ASSETS, "scan_button.png")
    if os.path.isfile(icon_path):
        app.setWindowIcon(QIcon(icon_path))
    w = Main()
    if "--tray" not in sys.argv:
        w.show()
    sys.exit(app.exec())

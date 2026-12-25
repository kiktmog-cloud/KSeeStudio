"""
K-See Studio (케이씨 스튜디오) - 초경량 무광고 이미지 뷰어 & 인쇄/ImageMagick 스튜디오
모드 전환: 단일 뷰 <-> Enter 키 누르면 폴더 내 전체 썸네일 바둑판 그리드
인쇄: N-up 분할 인쇄, 다중 선택 인쇄, 실시간 미리보기, Win32 프린터 설정 연동
ImageMagick 통합: 997KB 용량 압축, 1024px 리사이즈, 90/180도 회전, PNG/HEIC 변환, 테두리 추가
"""

import sys
import os
import io
import re
import json
import math
import time
import shutil
import subprocess
import ctypes
from ctypes import wintypes
from pathlib import Path

def _get_resource_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", os.path.dirname(sys.executable)))
    return Path(__file__).parent

def _get_user_data_dir() -> Path:
    if getattr(sys, "frozen", False):
        d = Path(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")) / "KSeeStudio"
        d.mkdir(parents=True, exist_ok=True)
        return d
    return Path(__file__).parent
from typing import List, Dict, Optional, Tuple
from datetime import datetime

from PIL import Image, ImageOps

from PyQt6.QtCore import (
    Qt, QSize, QPoint, QPointF, QRect, QRectF, QTimer, QThread, pyqtSignal,
    QObject, QRunnable, QThreadPool, QDir, QFileSystemWatcher, QEvent
)
from PyQt6.QtGui import (
    QAction, QActionGroup, QIcon, QPixmap, QImage, QPainter, QColor, QPen, QBrush,
    QKeySequence, QFont, QTransform, QWheelEvent, QMouseEvent,
    QPageSize, QPageLayout, QPainterPath, QFileSystemModel, QImageReader
)
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QStackedWidget, QLabel, QPushButton, QToolBar, QMenuBar, QMenu,
    QFileDialog, QMessageBox, QListWidget, QListWidgetItem, QSlider,
    QSpinBox, QComboBox, QCheckBox, QGroupBox, QFormLayout, QDialog,
    QDialogButtonBox, QProgressDialog, QScrollArea, QSplitter, QStatusBar,
    QGraphicsView, QGraphicsScene, QGraphicsPixmapItem, QGraphicsRectItem, QInputDialog,
    QLineEdit, QSizePolicy, QFrame, QTreeView, QHeaderView, QGraphicsDropShadowEffect,
    QGraphicsObject, QColorDialog, QTreeWidget, QTreeWidgetItem, QButtonGroup
)
from PyQt6.QtPrintSupport import QPrinter, QPrinterInfo
from PyQt6.QtNetwork import QLocalServer, QLocalSocket

# 지원 확장자
SUPPORTED_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".bmp", ".webp", ".gif", ".tiff", ".tif",
    ".ico", ".heic", ".heif", ".eps", ".svg", ".jfif"
}

def natural_sort_key(name: str):
    """자연 순서(Natural Sort) 키 함수: doc1, doc2, doc10 순 정렬"""
    return [int(c) if c.isdigit() else c.lower() for c in re.split(r"(\d+)", str(name))]

# Win32 DocumentPropertiesW 구조체 및 상수
CCHDEVICENAME = 32
CCHFORMNAME = 32
DM_IN_BUFFER = 8
DM_OUT_BUFFER = 2
DM_IN_PROMPT = 4

class _Win32DevModeHeader(ctypes.Structure):
    _fields_ = [
        ("dmDeviceName", wintypes.WCHAR * CCHDEVICENAME),
        ("dmSpecVersion", wintypes.WORD),
        ("dmDriverVersion", wintypes.WORD),
        ("dmSize", wintypes.WORD),
        ("dmDriverExtra", wintypes.WORD),
    ]


# ----------------------------------------------------------------------
# 1. 설정 관리
# ----------------------------------------------------------------------
class KSeeSettings:
    """사용자 설정 영구 저장 및 로드 (포터블 지원)"""
    CONFIG_PATH = _get_user_data_dir() / "ksee_settings.json"

    @classmethod
    def load(cls) -> dict:
        default_settings = {
            "theme": "system",  # 'system', 'dark', 'light'
            "last_folder": "",
            "thumb_size": 140,
            "wheel_action": "page",  # 'page': 이전다음, 'zoom': 줌
            "window_geometry": None,
            "target_kb": 997,
            "target_width": 1024,
            "border_color": "#D3D3D3",
            "border_size": 1,
            "mouse_mode": "hand",  # 'hand': 좌클릭 화면 스크롤, 'select': 좌클릭 영역 선택
            "grid_view_mode": 2,  # 1: 아주 큰 아이콘, 2: 큰/작은 아이콘, 3: 보통, 4: 소형, 5: 목록, 6: 자세히
            "allow_multi_instance": False  # True: 항상 새 창으로 열기, False: 기존 창에서 교체해서 열기 (알씨/꿀뷰 기본값)
        }
        if cls.CONFIG_PATH.exists():
            try:
                with open(cls.CONFIG_PATH, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    default_settings.update(data)
            except Exception:
                pass
        return default_settings

    @classmethod
    def save(cls, settings: dict):
        try:
            cls.CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
            with open(cls.CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(settings, f, ensure_ascii=False, indent=2)
        except Exception:
            pass


# ----------------------------------------------------------------------
# 2. ImageMagick 및 Pillow 하이브리드 스마트 실행기
# ----------------------------------------------------------------------
class ImageMagickRunner:
    """
    ImageMagick이 설치되어 있으면 고성능 CLI를 우선 사용하고,
    ImageMagick이 없는 환경에서도 Pillow(PIL)로 자동 폴백하여
    대부분의 작업을 순수 파이썬만으로 완전하게 처리하는 하이브리드 엔진
    """

    @staticmethod
    def get_magick_path() -> Optional[str]:
        return shutil.which("magick")

    @staticmethod
    def get_gs_path() -> Optional[str]:
        # Ghostscript 위치 자동 탐색
        gs = shutil.which("gswin64c.exe") or shutil.which("gswin32c.exe")
        if gs:
            return gs
        gs_dir = Path(r"C:\Program Files\gs")
        if gs_dir.exists():
            for sub in sorted(gs_dir.glob("gs*"), reverse=True):
                cand = sub / "bin" / "gswin64c.exe"
                if cand.exists():
                    return str(cand)
        return None

    @classmethod
    def run_command(cls, args: List[str]) -> Tuple[bool, str]:
        try:
            startupinfo = None
            if os.name == 'nt':
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startupinfo.wShowWindow = subprocess.SW_HIDE
            res = subprocess.run(
                args,
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                startupinfo=startupinfo,
                timeout=120
            )
            return (res.returncode == 0, res.stdout + res.stderr)
        except Exception as e:
            return (False, str(e))

    @classmethod
    def rotate(cls, file_paths: List[str], angle: int) -> Tuple[int, int]:
        """시계/반시계/180도 회전 (Magick 우선, 미설치 시 Pillow 폴백)"""
        magick = cls.get_magick_path()
        success = 0
        fail = 0

        for p in file_paths:
            if magick:
                ok, _ = cls.run_command([magick, p, "-auto-orient", "-rotate", str(angle), p])
                if ok:
                    success += 1
                    continue
            # Pillow 폴백
            try:
                with Image.open(p) as img:
                    img = ImageOps.exif_transpose(img)
                    if angle == 90:
                        img = img.transpose(Image.Transpose.ROTATE_270)
                    elif angle == -90:
                        img = img.transpose(Image.Transpose.ROTATE_90)
                    elif angle == 180:
                        img = img.transpose(Image.Transpose.ROTATE_180)
                    img.save(p, quality=95)
                success += 1
            except Exception:
                fail += 1

        return (success, fail)

    @classmethod
    def compress_size(cls, file_paths: List[str], max_kb: int = 997) -> Tuple[int, int, str]:
        """지정 용량 이하로 JPEG 압축하여 compressed/ 하위 폴더에 저장 (Magick 우선, 미설치 시 Pillow 이진탐색 압축 폴백)"""
        magick = cls.get_magick_path()
        success = 0
        fail = 0
        out_dir = ""

        target_bytes = max_kb * 1024

        for p in file_paths:
            src = Path(p)
            out_dir_path = src.parent / "compressed"
            out_dir_path.mkdir(exist_ok=True)
            out_dir = str(out_dir_path)
            dst = out_dir_path / f"{src.stem}.jpg"

            if magick:
                ok, _ = cls.run_command([
                    magick, str(src), "-auto-orient", "-strip",
                    "-define", f"jpeg:extent={max_kb}kb", str(dst)
                ])
                if ok:
                    success += 1
                    continue

            # Pillow 스마트 품질 이진 탐색 압축 폴백
            try:
                with Image.open(str(src)) as img:
                    img = ImageOps.exif_transpose(img)
                    if img.mode != "RGB":
                        img = img.convert("RGB")

                    low, high = 10, 95
                    best_buf = None

                    # 7회 이진 탐색으로 목표 용량 이하 최고 화질 수렴
                    for _ in range(7):
                        mid = (low + high) // 2
                        buf = io.BytesIO()
                        img.save(buf, format="JPEG", quality=mid, optimize=True)
                        if buf.tell() <= target_bytes:
                            best_buf = buf
                            low = mid + 1
                        else:
                            high = mid - 1

                    # 최소 품질로도 넘칠 경우 단계적 해상도 축소
                    if not best_buf:
                        scale = 0.9
                        w, h = img.size
                        while scale >= 0.3:
                            scaled = img.resize((max(32, int(w * scale)), max(32, int(h * scale))), Image.Resampling.LANCZOS)
                            buf = io.BytesIO()
                            scaled.save(buf, format="JPEG", quality=75, optimize=True)
                            if buf.tell() <= target_bytes:
                                best_buf = buf
                                break
                            scale -= 0.15
                        if not best_buf:
                            best_buf = buf

                    with open(dst, "wb") as f:
                        f.write(best_buf.getvalue())
                success += 1
            except Exception:
                fail += 1

        return (success, fail, out_dir)

    @classmethod
    def resize_width(cls, file_paths: List[str], target_width: int = 1024) -> Tuple[int, int]:
        """가로 해상도를 target_width로 조절하고 세로 비율 유지하여 _resized 접미어로 저장 (Magick 우선, 미설치 시 Pillow 폴백)"""
        magick = cls.get_magick_path()
        success = 0
        fail = 0

        for p in file_paths:
            src = Path(p)
            dst = src.parent / f"{src.stem}_resized.jpg"

            if magick:
                ok, _ = cls.run_command([
                    magick, str(src), "-resize", f"{target_width}x",
                    "-quality", "100", str(dst)
                ])
                if ok:
                    success += 1
                    continue

            # Pillow 폴백
            try:
                with Image.open(str(src)) as img:
                    img = ImageOps.exif_transpose(img)
                    w, h = img.size
                    new_h = max(1, int(h * (target_width / w)))
                    resized = img.resize((target_width, new_h), Image.Resampling.LANCZOS)
                    if resized.mode in ("RGBA", "LA", "P"):
                        bg = Image.new("RGB", resized.size, (255, 255, 255))
                        converted = resized.convert("RGBA")
                        bg.paste(converted, mask=converted.split()[3])
                        resized = bg
                    elif resized.mode != "RGB":
                        resized = resized.convert("RGB")
                    resized.save(dst, "JPEG", quality=100)
                success += 1
            except Exception:
                fail += 1

        return (success, fail)

    @classmethod
    def convert_to_jpg(cls, file_paths: List[str]) -> Tuple[int, int]:
        """PNG/HEIC 등을 투명 배경 제거(흰색 채움) 후 고품질 JPG로 변환 (Magick 우선, 미설치 시 Pillow 폴백)"""
        magick = cls.get_magick_path()
        success = 0
        fail = 0

        for p in file_paths:
            src = Path(p)
            dst = src.parent / f"{src.stem}.jpg"

            # HEIC 파일인 경우 Magick 필수
            if src.suffix.lower() in (".heic", ".heif") and not magick:
                fail += 1
                continue

            if magick:
                ok, _ = cls.run_command([
                    magick, str(src), "-quality", "100",
                    "-background", "white", "-alpha", "remove", "-alpha", "off", str(dst)
                ])
                if ok:
                    success += 1
                    continue

            # Pillow 폴백 (PNG, WebP, BMP 등)
            try:
                with Image.open(str(src)) as img:
                    img = ImageOps.exif_transpose(img)
                    if img.mode in ("RGBA", "LA", "P"):
                        bg = Image.new("RGB", img.size, (255, 255, 255))
                        converted = img.convert("RGBA")
                        bg.paste(converted, mask=converted.split()[3])
                        img = bg
                    elif img.mode != "RGB":
                        img = img.convert("RGB")
                    img.save(dst, "JPEG", quality=100)
                success += 1
            except Exception:
                fail += 1

        return (success, fail)

    @classmethod
    def add_border(cls, file_paths: List[str], border_size: int = 1, border_color: str = "#D3D3D3") -> Tuple[int, int, str]:
        """테두리(외곽선) 1px 넣기 후 bordered/ 하위 폴더에 저장 (Magick 우선, 미설치 시 Pillow 폴백)"""
        magick = cls.get_magick_path()
        success = 0
        fail = 0
        out_dir = ""

        for p in file_paths:
            src = Path(p)
            out_dir_path = src.parent / "bordered"
            out_dir_path.mkdir(exist_ok=True)
            out_dir = str(out_dir_path)
            dst = out_dir_path / src.name

            if magick:
                ok, _ = cls.run_command([
                    magick, str(src), "-auto-orient", "-strip",
                    "-bordercolor", border_color,
                    "-border", f"{border_size}x{border_size}", str(dst)
                ])
                if ok:
                    success += 1
                    continue

            # Pillow 폴백
            try:
                with Image.open(str(src)) as img:
                    img = ImageOps.exif_transpose(img)
                    bordered = ImageOps.expand(img, border=border_size, fill=border_color)
                    bordered.save(dst, quality=95)
                success += 1
            except Exception:
                fail += 1

        return (success, fail, out_dir)

    @classmethod
    def eps_to_pdf(cls, file_paths: List[str]) -> Tuple[int, int]:
        """EPS를 PDF로 변환 (Ghostscript 또는 ImageMagick 필수)"""
        gs = cls.get_gs_path()
        magick = cls.get_magick_path()
        success = 0
        fail = 0
        for p in file_paths:
            src = Path(p)
            dst = src.parent / f"{src.stem}.pdf"
            if gs:
                ok, _ = cls.run_command([
                    gs, "-dNOPAUSE", "-dBATCH", "-dEPSCrop",
                    "-sDEVICE=pdfwrite", f"-sOutputFile={dst}", str(src)
                ])
                if ok:
                    success += 1
                    continue
            elif magick:
                ok, _ = cls.run_command([magick, str(src), str(dst)])
                if ok:
                    success += 1
                    continue
            fail += 1
        return (success, fail)


# ----------------------------------------------------------------------
# 3. 비동기 썸네일 로더 (가상화 및 고속 렌더링)
# ----------------------------------------------------------------------
class ThumbnailSignals(QObject):
    ready = pyqtSignal(str, QImage, int, int)  # file_path, scaled_image, orig_w, orig_h


class ThumbnailTask(QRunnable):
    """백그라운드 스레드에서 QImage 및 원본 해상도를 추출하여 메인 스레드로 안전하게 전달"""
    def __init__(self, file_path: str, thumb_size: int, signals: ThumbnailSignals):
        super().__init__()
        self.file_path = file_path
        self.thumb_size = thumb_size
        self.signals = signals

    def run(self):
        try:
            orig_w, orig_h = 0, 0
            scaled = None
            try:
                reader = QImageReader(self.file_path)
                reader.setAutoTransform(True)
                size = reader.size()
                if size.isValid() and size.width() > 0 and size.height() > 0:
                    orig_w, orig_h = size.width(), size.height()
                    if orig_w >= orig_h:
                        target_w = self.thumb_size
                        target_h = max(1, int(orig_h * self.thumb_size / orig_w))
                    else:
                        target_h = self.thumb_size
                        target_w = max(1, int(orig_w * self.thumb_size / orig_h))
                    reader.setScaledSize(QSize(target_w, target_h))
                    scaled = reader.read()
            except Exception:
                scaled = None

            if scaled is None or scaled.isNull():
                img = QImage(self.file_path)
                if not img.isNull():
                    orig_w, orig_h = img.width(), img.height()
                    scaled = img.scaled(
                        self.thumb_size, self.thumb_size,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation
                    )

            if scaled and not scaled.isNull():
                self.signals.ready.emit(self.file_path, scaled, orig_w, orig_h)
        except Exception:
            pass


# ----------------------------------------------------------------------
# 4. 8개 조절 핸들 및 크롭/벡터 사각형 그래픽 엔진
# ----------------------------------------------------------------------
class HandleId:
    NONE = 0
    NW = 1
    N = 2
    NE = 3
    E = 4
    SE = 5
    S = 6
    SW = 7
    W = 8
    BODY = 9

def get_handle_positions(rect: QRectF) -> Dict[int, QPointF]:
    return {
        HandleId.NW: rect.topLeft(),
        HandleId.N: QPointF(rect.center().x(), rect.top()),
        HandleId.NE: rect.topRight(),
        HandleId.E: QPointF(rect.right(), rect.center().y()),
        HandleId.SE: rect.bottomRight(),
        HandleId.S: QPointF(rect.center().x(), rect.bottom()),
        HandleId.SW: rect.bottomLeft(),
        HandleId.W: QPointF(rect.left(), rect.center().y()),
    }

def hit_test_rect(rect: QRectF, pt: QPointF, zoom: float, has_body: bool = True, stroke_width: int = 1) -> int:
    """사각형의 8개 핸들 및 내부/경계 히트 테스트"""
    if rect.isEmpty() or rect.width() <= 0 or rect.height() <= 0:
        return HandleId.NONE

    # 핸들 클릭 감지 반경 (화면 기준 약 9~10px)
    r = 9.0 / max(0.001, zoom)
    r2 = r * r

    handles = get_handle_positions(rect)
    for hid, hpos in handles.items():
        dx = pt.x() - hpos.x()
        dy = pt.y() - hpos.y()
        if (dx * dx + dy * dy) <= r2:
            return hid

    if has_body:
        margin = max(5.0, stroke_width / 2.0) / max(0.001, zoom)
        expanded = rect.adjusted(-margin, -margin, margin, margin)
        if expanded.contains(pt):
            return HandleId.BODY

    return HandleId.NONE

def cursor_for_handle(hid: int) -> Qt.CursorShape:
    if hid in (HandleId.NW, HandleId.SE):
        return Qt.CursorShape.SizeFDiagCursor
    elif hid in (HandleId.NE, HandleId.SW):
        return Qt.CursorShape.SizeBDiagCursor
    elif hid in (HandleId.N, HandleId.S):
        return Qt.CursorShape.SizeVerCursor
    elif hid in (HandleId.E, HandleId.W):
        return Qt.CursorShape.SizeHorCursor
    elif hid == HandleId.BODY:
        return Qt.CursorShape.SizeAllCursor
    return Qt.CursorShape.ArrowCursor

def resize_rect_by_handle(rect: QRectF, hid: int, pt: QPointF, bounds: Optional[QRectF] = None, keep_aspect: bool = False) -> QRectF:
    l, t, r, b = rect.left(), rect.top(), rect.right(), rect.bottom()

    if hid == HandleId.NW:
        l, t = pt.x(), pt.y()
    elif hid == HandleId.N:
        t = pt.y()
    elif hid == HandleId.NE:
        r, t = pt.x(), pt.y()
    elif hid == HandleId.E:
        r = pt.x()
    elif hid == HandleId.SE:
        r, b = pt.x(), pt.y()
    elif hid == HandleId.S:
        b = pt.y()
    elif hid == HandleId.SW:
        l, b = pt.x(), pt.y()
    elif hid == HandleId.W:
        l = pt.x()

    res = QRectF(QPointF(l, t), QPointF(r, b)).normalized()

    if keep_aspect:
        side = max(res.width(), res.height())
        if hid in (HandleId.SE, HandleId.E, HandleId.S):
            res.setWidth(side)
            res.setHeight(side)
        elif hid in (HandleId.NW, HandleId.W, HandleId.N):
            res = QRectF(res.right() - side, res.bottom() - side, side, side)
        elif hid == HandleId.NE:
            res = QRectF(res.left(), res.bottom() - side, side, side)
        elif hid == HandleId.SW:
            res = QRectF(res.right() - side, res.top(), side, side)

    if bounds:
        res = res.intersected(bounds)
    return res


class CropOverlayItem(QGraphicsObject):
    """
    크롭 선택 영역 및 8개 조절 핸들 오버레이
    - 바깥 딤 마스크: 잘려나갈 바깥 영역을 반투명하게 어둡게 표시
    - 8개 조절 핸들: 꼭짓점 4개 + 변 중앙 4개
    - 파란색 점선 테두리
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self._rect = QRectF()
        self._image_rect = QRectF()
        self.zoom_factor = 1.0
        self.setZValue(120)
        self.setVisible(False)

    def set_rect(self, rect: QRectF, img_rect: QRectF):
        self.prepareGeometryChange()
        self._rect = rect.normalized()
        self._image_rect = img_rect
        self.update()

    def rect(self) -> QRectF:
        return self._rect

    def boundingRect(self) -> QRectF:
        if self._image_rect.isValid():
            return self._image_rect.adjusted(-20, -20, 20, 20)
        return self._rect.adjusted(-20, -20, 20, 20)

    def paint(self, painter: QPainter, option, widget=None):
        if self._rect.isEmpty() or not self._image_rect.isValid():
            return

        # 1. 원본 이미지 영역 중 선택되지 않은 영역을 반투명 검정(딤 마스크)으로 채움 (OddEvenFill 초고속 렌더링)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        mask_path = QPainterPath()
        mask_path.setFillRule(Qt.FillRule.OddEvenFill)
        mask_path.addRect(self._image_rect)
        mask_path.addRect(self._rect)
        painter.fillPath(mask_path, QBrush(QColor(0, 0, 0, 110)))

        # 2. 선택 박스 내부 반투명 파란색
        painter.fillRect(self._rect, QBrush(QColor(0, 120, 215, 30)))

        # 3. 파란 점선 테두리
        sel_pen = QPen(QColor(0, 120, 215), 1.5, Qt.PenStyle.DashLine)
        sel_pen.setCosmetic(True)
        painter.setPen(sel_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(self._rect)

        # 4. 8개 조절 핸들 (화면 기준 8px 흰색 사각형 + 파란 테두리)
        h_size = 8.0 / max(0.001, self.zoom_factor)
        h_pen = QPen(QColor(0, 90, 180), 1.2)
        h_pen.setCosmetic(True)
        painter.setPen(h_pen)
        painter.setBrush(QBrush(QColor(255, 255, 255)))

        handles = get_handle_positions(self._rect)
        for hid, pos in handles.items():
            hr = QRectF(pos.x() - h_size / 2, pos.y() - h_size / 2, h_size, h_size)
            painter.drawRect(hr)


class VectorRectItem(QGraphicsObject):
    """
    고화질 부동 벡터 사각형 (다중 생성, 8개 조절 핸들, 테두리/채우기 색상 및 굵기 조절 지원)
    """
    def __init__(self, rect: QRectF, pen_color=QColor(255, 0, 0), pen_width=5, fill_color=QColor(0, 0, 0, 0), parent=None):
        super().__init__(parent)
        self._rect = rect.normalized()
        self.pen_color = QColor(pen_color)
        self.pen_width = int(pen_width)
        self.fill_color = QColor(fill_color)
        self.is_selected = True
        self.setZValue(150)
        self.zoom_factor = 1.0

    def rect(self) -> QRectF:
        return self._rect

    def set_rect(self, rect: QRectF):
        self.prepareGeometryChange()
        self._rect = rect.normalized()
        self.update()

    def boundingRect(self) -> QRectF:
        pad = max(12.0, (self.pen_width + 12) / max(0.001, self.zoom_factor))
        return self._rect.adjusted(-pad, -pad, pad, pad)

    def paint(self, painter: QPainter, option, widget=None):
        if self._rect.isEmpty() or self._rect.width() <= 0 or self._rect.height() <= 0:
            return

        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 1. 채우기 (Fill)
        if self.fill_color.alpha() > 0:
            painter.setBrush(QBrush(self.fill_color))
        else:
            painter.setBrush(Qt.BrushStyle.NoBrush)

        # 2. 테두리 (Stroke)
        pen = QPen(self.pen_color, float(self.pen_width), Qt.PenStyle.SolidLine)
        pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        painter.setPen(pen)
        painter.drawRect(self._rect)

        # 3. 선택 상태일 때: 파란 점선 바운딩 박스 & 8개 조절 핸들 표시
        if self.is_selected:
            sel_pen = QPen(QColor(0, 120, 215), 1.0, Qt.PenStyle.DashLine)
            sel_pen.setCosmetic(True)
            painter.setPen(sel_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(self._rect)

            # 8개 핸들 그리기
            h_size = 7.0 / max(0.001, self.zoom_factor)
            h_pen = QPen(QColor(0, 90, 180), 1.0)
            h_pen.setCosmetic(True)
            painter.setPen(h_pen)
            painter.setBrush(QBrush(QColor(255, 255, 255)))

            handles = get_handle_positions(self._rect)
            for hid, pos in handles.items():
                hr = QRectF(pos.x() - h_size / 2, pos.y() - h_size / 2, h_size, h_size)
                painter.drawRect(hr)


class VectorHighlightItem(QGraphicsObject):
    """
    고화질 부동 벡터 형광펜 (다중 생성, 8개 조절 핸들, Multiply 블렌딩 투과, 색상/농도 조절 지원)
    """
    def __init__(self, rect: QRectF, color=QColor(255, 235, 59), opacity=0.70, parent=None):
        super().__init__(parent)
        self._rect = rect.normalized()
        self.color = QColor(color)
        self.opacity = float(opacity)
        self.is_selected = True
        self.setZValue(140)
        self.zoom_factor = 1.0

    def rect(self) -> QRectF:
        return self._rect

    def set_rect(self, rect: QRectF):
        self.prepareGeometryChange()
        self._rect = rect.normalized()
        self.update()

    def boundingRect(self) -> QRectF:
        pad = max(12.0, 12.0 / max(0.001, self.zoom_factor))
        return self._rect.adjusted(-pad, -pad, pad, pad)

    def paint(self, painter: QPainter, option, widget=None):
        if self._rect.isEmpty() or self._rect.width() <= 0 or self._rect.height() <= 0:
            return

        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 1. 형광펜 영역 채우기 (Multiply 합성 모드로 원본 텍스트/그림 선명 투과)
        painter.save()
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Multiply)
        alpha = int(255 * max(0.15, min(1.0, self.opacity)))
        fill_col = QColor(self.color.red(), self.color.green(), self.color.blue(), alpha)
        painter.fillRect(self._rect, fill_col)
        painter.restore()

        # 2. 선택 상태일 때: 세련된 오렌지 점선 테두리 & 8개 조절 핸들 표시
        if self.is_selected:
            sel_pen = QPen(QColor(234, 88, 12), 1.0, Qt.PenStyle.DashLine)
            sel_pen.setCosmetic(True)
            painter.setPen(sel_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(self._rect)

            # 8개 핸들 그리기
            h_size = 7.0 / max(0.001, self.zoom_factor)
            h_pen = QPen(QColor(234, 88, 12), 1.0)
            h_pen.setCosmetic(True)
            painter.setPen(h_pen)
            painter.setBrush(QBrush(QColor(255, 255, 255)))

            handles = get_handle_positions(self._rect)
            for hid, pos in handles.items():
                hr = QRectF(pos.x() - h_size / 2, pos.y() - h_size / 2, h_size, h_size)
                painter.drawRect(hr)


# ----------------------------------------------------------------------
# 5. 단일 이미지 뷰어 캔버스 (Single Image Viewer)
# ----------------------------------------------------------------------
class SingleImageViewer(QGraphicsView):
    """단일 이미지 고품질 뷰어 (알씨 단일 뷰 완벽 재현 + 8핸들 정밀 크롭 & 다중 사각형 그리기 & 되돌리기)"""
    enterPressed = pyqtSignal()
    prevRequested = pyqtSignal()
    nextRequested = pyqtSignal()
    deleteRequested = pyqtSignal()
    renameRequested = pyqtSignal()
    rotateRequested = pyqtSignal(int)
    fileDropped = pyqtSignal(list)
    selectionChanged = pyqtSignal(QRectF)
    zoomChanged = pyqtSignal(float)
    mouseModeChanged = pyqtSignal(str)
    modifiedChanged = pyqtSignal(bool)
    activeRectChanged = pyqtSignal(bool, QColor, QColor, int)
    activeHighlightChanged = pyqtSignal(bool, QColor, float)
    cropApplied = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.scene = QGraphicsScene(self)
        self.setScene(self.scene)
        self.pixmap_item = QGraphicsPixmapItem()
        self.scene.addItem(self.pixmap_item)

        # 캔버스 배경색: 완전 검정이 아닌 눈이 가장 편안한 딥 차콜 다크 그레이 (#262626, 포토샵/라이트룸 표준)
        self.setBackgroundBrush(QBrush(QColor("#262626")))
        self.setStyleSheet("background-color: #262626; border: none;")

        # 이미지 주위에 은은한 드롭 섀도우를 입혀 어두운 사진도 캔버스와 또렷이 구분
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(20)
        shadow.setColor(QColor(0, 0, 0, 150))
        shadow.setOffset(0, 2)
        self.pixmap_item.setGraphicsEffect(shadow)

        # 8개 조절 핸들을 갖춘 크롭 오버레이 (딤 마스크 + 8핸들)
        self.crop_overlay = CropOverlayItem()
        self.scene.addItem(self.crop_overlay)

        # 하위 호환용 더미 selection_item (기존 참조 안전 보장)
        self.selection_item = QGraphicsRectItem()
        self.selection_item.setVisible(False)
        self.scene.addItem(self.selection_item)

        self.current_image_path: Optional[str] = None
        self.current_pixmap: Optional[QPixmap] = None
        self.zoom_factor = 1.0
        self.wheel_mode = "page"  # 'page' or 'zoom'
        self.mouse_mode = "hand"  # 'hand' (화면 이동), 'select' (크롭 영역 선택), 'rect' (사각형 그리기)
        self._space_pressed = False
        self._did_space_drag = False

        # 되돌리기 (Undo / Redo) 및 수정 상태
        self.undo_stack: List[QPixmap] = []
        self.redo_stack: List[QPixmap] = []
        self.is_modified = False

        # 벡터 사각형 관리
        self.rect_items: List[VectorRectItem] = []
        self._removed_rect_stack: List[VectorRectItem] = []
        self.active_rect_item: Optional[VectorRectItem] = None
        self.current_rect_color = QColor(255, 0, 0)      # 기본 빨강
        self.current_fill_color = QColor(0, 0, 0, 0)      # 기본 투명
        self.current_rect_width = 5                       # 기본 5px

        # 벡터 형광펜 관리
        self.highlight_items: List[VectorHighlightItem] = []
        self._removed_highlight_stack: List[VectorHighlightItem] = []
        self.active_highlight_item: Optional[VectorHighlightItem] = None
        self.current_highlight_color = QColor(255, 235, 59)  # 기본 형광 노랑 (#FFE600)
        self.current_highlight_opacity = 0.70                # 기본 70%

        # 마우스 드래그 조작 상태 관리
        self._is_selecting = False
        self._select_start_scene = QPointF()
        self._select_end_scene = QPointF()
        self._crop_active_handle = HandleId.NONE
        self._crop_move_start_scene = QPointF()
        self._crop_orig_rect = QRectF()

        self._rect_active_handle = HandleId.NONE
        self._rect_move_start_scene = QPointF()
        self._rect_orig_rect = QRectF()
        self._is_creating_rect = False
        self._rect_start_scene = QPointF()

        self._highlight_active_handle = HandleId.NONE
        self._highlight_move_start_scene = QPointF()
        self._highlight_orig_rect = QRectF()
        self._is_creating_highlight = False
        self._highlight_start_scene = QPointF()

        self._is_panning = False
        self._pan_start = QPoint()
        self._right_press_pos = QPoint()
        self._is_right_dragging = False
        self._suppress_next_context_menu = False

        self.setRenderHints(
            QPainter.RenderHint.Antialiasing |
            QPainter.RenderHint.SmoothPixmapTransform
        )
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)

        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)

        # 화면 좌/우 오버레이 네비게이션 버튼 (알씨/꿀뷰 스타일 플로팅 버튼)
        btn_style = """
            QPushButton {
                background-color: rgba(30, 30, 30, 130);
                color: #FFFFFF;
                border: 1px solid rgba(255, 255, 255, 45);
                border-radius: 24px;
                font-size: 20px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: rgba(0, 120, 215, 220);
                border: 1px solid rgba(255, 255, 255, 140);
                color: #FFFFFF;
            }
            QPushButton:pressed {
                background-color: rgba(0, 90, 180, 240);
            }
        """
        self.btn_prev_overlay = QPushButton("◀", self)
        self.btn_prev_overlay.setFixedSize(48, 48)
        self.btn_prev_overlay.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_prev_overlay.setToolTip("이전 이미지 보기 (← / Backspace / [ )")
        self.btn_prev_overlay.setStyleSheet(btn_style)
        self.btn_prev_overlay.clicked.connect(self.prevRequested.emit)
        self.btn_prev_overlay.hide()

        self.btn_next_overlay = QPushButton("▶", self)
        self.btn_next_overlay.setFixedSize(48, 48)
        self.btn_next_overlay.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_next_overlay.setToolTip("다음 이미지 보기 (→ / Space / ] )")
        self.btn_next_overlay.setStyleSheet(btn_style)
        self.btn_next_overlay.clicked.connect(self.nextRequested.emit)
        self.btn_next_overlay.hide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_overlay_buttons()
        if getattr(self, "_needs_initial_fit", False):
            self._needs_initial_fit = False
            self.fit_smart()

    def _position_overlay_buttons(self):
        if hasattr(self, "btn_prev_overlay") and hasattr(self, "btn_next_overlay"):
            h = self.height()
            w = self.width()
            bw = self.btn_prev_overlay.width()
            bh = self.btn_prev_overlay.height()
            y = max(10, (h - bh) // 2)
            self.btn_prev_overlay.move(14, y)
            self.btn_next_overlay.move(max(20, w - bw - 14), y)
            self.btn_prev_overlay.raise_()
            self.btn_next_overlay.raise_()

    def load_image(self, path: str):
        self.clear_selection()
        self.cancel_rects()
        self.cancel_highlights()
        self.undo_stack.clear()
        self.redo_stack.clear()
        self._removed_rect_stack.clear()
        self._removed_highlight_stack.clear()
        self.is_modified = False
        self.modifiedChanged.emit(False)

        self.current_image_path = path
        pix = QPixmap(path)
        if pix.isNull():
            self.btn_prev_overlay.hide()
            self.btn_next_overlay.hide()
            return False
        self.current_pixmap = pix
        self.pixmap_item.setPixmap(pix)
        self.scene.setSceneRect(QRectF(pix.rect()))
        self.fit_smart()
        if not self.isVisible() or self.viewport().width() <= 640:
            self._needs_initial_fit = True
        self.btn_prev_overlay.show()
        self.btn_next_overlay.show()
        self._position_overlay_buttons()
        self._update_cursor()
        return True

    def _sync_zoom_to_items(self):
        if hasattr(self, 'crop_overlay'):
            self.crop_overlay.zoom_factor = self.zoom_factor
            self.crop_overlay.update()
        if hasattr(self, 'rect_items'):
            for item in self.rect_items:
                item.zoom_factor = self.zoom_factor
                item.update()
        if hasattr(self, 'highlight_items'):
            for item in self.highlight_items:
                item.zoom_factor = self.zoom_factor
                item.update()

    def fit_smart(self):
        """스마트 화면 맞춤 (원본 유지 또는 화면 축소 맞춤)"""
        if not self.current_pixmap or self.current_pixmap.isNull():
            return
        self.resetTransform()
        rect = QRectF(self.current_pixmap.rect())
        self.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)
        scale = self.transform().m11()

        if scale >= 1.0:
            self.zoom_original()
        else:
            self.zoom_factor = scale
            self.centerOn(self.pixmap_item)
            self._sync_zoom_to_items()
            self.zoomChanged.emit(self.zoom_factor)

    def fit_to_window(self):
        if not self.current_pixmap or self.current_pixmap.isNull():
            return
        self.resetTransform()
        rect = QRectF(self.current_pixmap.rect())
        self.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)
        self.zoom_factor = self.transform().m11()
        self._sync_zoom_to_items()
        self.zoomChanged.emit(self.zoom_factor)

    def zoom_original(self):
        if not self.current_pixmap or self.current_pixmap.isNull():
            return
        self.resetTransform()
        self.zoom_factor = 1.0
        self.centerOn(self.pixmap_item)
        self._sync_zoom_to_items()
        self.zoomChanged.emit(self.zoom_factor)

    def zoom_by(self, factor: float):
        self.scale(factor, factor)
        self.zoom_factor *= factor
        self._sync_zoom_to_items()
        self.zoomChanged.emit(self.zoom_factor)

    # ------------------------------------------------------------------
    # 되돌리기 (Undo / Redo) 및 저장
    # ------------------------------------------------------------------
    def push_undo(self):
        if self.current_pixmap and not self.current_pixmap.isNull():
            self.undo_stack.append(QPixmap(self.current_pixmap))
            if len(self.undo_stack) > 30:
                self.undo_stack.pop(0)
            self.redo_stack.clear()

    def undo(self) -> bool:
        # 1. 화면에 미적용된 부동 형광펜(highlight_items)이 있는 경우: 가장 최근 형광펜 취소/제거
        if self.highlight_items:
            target = self.active_highlight_item if (self.active_highlight_item in self.highlight_items) else self.highlight_items[-1]
            try:
                self.scene.removeItem(target)
            except Exception:
                pass
            self.highlight_items.remove(target)
            self._removed_highlight_stack.append(target)

            if self.highlight_items:
                self.set_active_highlight(self.highlight_items[-1])
            else:
                self.set_active_highlight(None)
                self.activeHighlightChanged.emit(False, self.current_highlight_color, self.current_highlight_opacity)
            self.update()

            msg = f"↩ 형광펜 생성을 취소했습니다. (남은 형광펜: {len(self.highlight_items)}개)"
            if hasattr(self.window(), 'statusBar') and self.window().statusBar():
                self.window().statusBar().showMessage(msg, 3000)
            return True

        # 2. 화면에 미적용된 부동 사각형(rect_items)이 있는 경우: 가장 최근 사각형(또는 활성 사각형) 취소/제거
        if self.rect_items:
            target = self.active_rect_item if (self.active_rect_item in self.rect_items) else self.rect_items[-1]
            try:
                self.scene.removeItem(target)
            except Exception:
                pass
            self.rect_items.remove(target)
            self._removed_rect_stack.append(target)

            if self.rect_items:
                self.set_active_rect(self.rect_items[-1])
            else:
                self.set_active_rect(None)
                self.activeRectChanged.emit(False, self.current_rect_color, self.current_fill_color, self.current_rect_width)
            self.update()

            msg = f"↩ 사각형 생성을 취소했습니다. (남은 사각형: {len(self.rect_items)}개)"
            if hasattr(self.window(), 'statusBar') and self.window().statusBar():
                self.window().statusBar().showMessage(msg, 3000)
            return True

        # 3. 미적용 도형이 없으면 기존 비트맵 Undo 스택 복원 (크롭, 각인된 도형 등)
        if not self.undo_stack or not self.current_pixmap:
            return False
        self.redo_stack.append(QPixmap(self.current_pixmap))
        prev_pix = self.undo_stack.pop()
        self.current_pixmap = prev_pix
        self.pixmap_item.setPixmap(prev_pix)
        self.scene.setSceneRect(QRectF(prev_pix.rect()))
        self.clear_selection()
        self.cancel_rects()
        self.cancel_highlights()
        self.fit_smart()
        self.is_modified = (len(self.undo_stack) > 0)
        self.modifiedChanged.emit(self.is_modified)
        msg = f"↩ 이전 상태로 되돌렸습니다. (되돌리기 가능: {len(self.undo_stack)}단계)"
        if hasattr(self.window(), 'statusBar') and self.window().statusBar():
            self.window().statusBar().showMessage(msg, 3000)
        return True

    def redo(self) -> bool:
        # 1. 방금 취소했던 형광펜 객체가 스택에 있으면 복원
        if getattr(self, '_removed_highlight_stack', None):
            target = self._removed_highlight_stack.pop()
            if target not in self.highlight_items:
                self.scene.addItem(target)
                self.highlight_items.append(target)
                self.set_active_highlight(target)
                self.update()
                msg = f"↪ 형광펜을 다시 복원했습니다. (총 형광펜: {len(self.highlight_items)}개)"
                if hasattr(self.window(), 'statusBar') and self.window().statusBar():
                    self.window().statusBar().showMessage(msg, 3000)
                return True

        # 2. 방금 취소했던 사각형 객체가 스택에 있으면 복원
        if getattr(self, '_removed_rect_stack', None):
            target = self._removed_rect_stack.pop()
            if target not in self.rect_items:
                self.scene.addItem(target)
                self.rect_items.append(target)
                self.set_active_rect(target)
                self.update()
                msg = f"↪ 사각형을 다시 복원했습니다. (총 사각형: {len(self.rect_items)}개)"
                if hasattr(self.window(), 'statusBar') and self.window().statusBar():
                    self.window().statusBar().showMessage(msg, 3000)
                return True

        # 3. 비트맵 Redo 스택 복원
        if not self.redo_stack or not self.current_pixmap:
            return False
        self.undo_stack.append(QPixmap(self.current_pixmap))
        next_pix = self.redo_stack.pop()
        self.current_pixmap = next_pix
        self.pixmap_item.setPixmap(next_pix)
        self.scene.setSceneRect(QRectF(next_pix.rect()))
        self.clear_selection()
        self.cancel_rects()
        self.cancel_highlights()
        self.fit_smart()
        self.is_modified = True
        self.modifiedChanged.emit(True)
        msg = f"↪ 다시 실행했습니다. (다시실행 가능: {len(self.redo_stack)}단계)"
        if hasattr(self.window(), 'statusBar') and self.window().statusBar():
            self.window().statusBar().showMessage(msg, 3000)
        return True

    def save_current_image(self) -> bool:
        """현재 수정된 이미지를 원본 파일에 덮어쓰기 저장"""
        if not self.current_pixmap or not self.current_image_path:
            return False

        ext = os.path.splitext(self.current_image_path)[1].lower()
        ok = False
        try:
            if ext in (".jpg", ".jpeg"):
                pix = self.current_pixmap
                if pix.hasAlphaChannel():
                    bg = QPixmap(pix.size())
                    bg.fill(Qt.GlobalColor.white)
                    p = QPainter(bg)
                    p.drawPixmap(0, 0, pix)
                    p.end()
                    ok = bg.save(self.current_image_path, "JPG", 95)
                else:
                    ok = pix.save(self.current_image_path, "JPG", 95)
            elif ext == ".png":
                ok = self.current_pixmap.save(self.current_image_path, "PNG")
            elif ext == ".webp":
                ok = self.current_pixmap.save(self.current_image_path, "WEBP", 95)
            elif ext == ".bmp":
                ok = self.current_pixmap.save(self.current_image_path, "BMP")
            else:
                ok = self.current_pixmap.save(self.current_image_path)
        except Exception as e:
            QMessageBox.warning(self, "저장 실패", f"파일 저장 중 오류가 발생했습니다:\n{e}")
            return False

        if ok:
            self.is_modified = False
            self.undo_stack.clear()
            self.redo_stack.clear()
            self.modifiedChanged.emit(False)
            msg = f"💾 저장이 완료되었습니다: {os.path.basename(self.current_image_path)}"
            if hasattr(self.window(), 'statusBar') and self.window().statusBar():
                self.window().statusBar().showMessage(msg, 5000)
            return True
        else:
            QMessageBox.warning(self, "저장 실패", f"파일을 저장하지 못했습니다:\n{self.current_image_path}")
            return False

    # ------------------------------------------------------------------
    # 영역 선택 및 8핸들 크롭 관련 헬퍼 함수
    # ------------------------------------------------------------------
    def _update_selection_item(self):
        if not self.current_pixmap or self.current_pixmap.isNull():
            self.clear_selection()
            return

        raw_rect = QRectF(self._select_start_scene, self._select_end_scene).normalized()
        img_rect = QRectF(self.current_pixmap.rect())
        clamped = raw_rect.intersected(img_rect)

        if not clamped.isEmpty() and clamped.width() > 1 and clamped.height() > 1:
            self.crop_overlay.set_rect(clamped, img_rect)
            self.crop_overlay.zoom_factor = self.zoom_factor
            self.crop_overlay.setVisible(True)
            self.selection_item.setRect(clamped)
            self.selection_item.setVisible(False)
            self.selectionChanged.emit(clamped)
        else:
            self.crop_overlay.setVisible(False)
            self.crop_overlay.set_rect(QRectF(), QRectF())
            self.selection_item.setVisible(False)
            self.selectionChanged.emit(QRectF())

    def get_selection_image_rect(self) -> QRect:
        """원본 이미지 픽셀 기준 선택 사각형 (QRect) 반환"""
        if not self.crop_overlay.isVisible() or not self.current_pixmap:
            return QRect()
        rf = self.crop_overlay.rect()
        x = max(0, int(round(rf.x())))
        y = max(0, int(round(rf.y())))
        w = min(self.current_pixmap.width() - x, int(round(rf.width())))
        h = min(self.current_pixmap.height() - y, int(round(rf.height())))
        if w <= 0 or h <= 0:
            return QRect()
        return QRect(x, y, w, h)

    def get_selection_screen_size(self) -> Tuple[int, int]:
        """현재 화면 배율 기준 표시 픽셀 크기 (가로, 세로) 반환"""
        rect = self.get_selection_image_rect()
        if rect.isEmpty():
            return 0, 0
        sw = max(1, int(round(rect.width() * self.zoom_factor)))
        sh = max(1, int(round(rect.height() * self.zoom_factor)))
        return sw, sh

    def has_selection(self) -> bool:
        """현재 유효한 영역이 선택되어 있는지 여부"""
        return not self.get_selection_image_rect().isEmpty()

    def clear_selection(self):
        """선택 영역 해제"""
        self.crop_overlay.setVisible(False)
        self.crop_overlay.set_rect(QRectF(), QRectF())
        self.selection_item.setVisible(False)
        self._is_selecting = False
        self._crop_active_handle = HandleId.NONE
        self.selectionChanged.emit(QRectF())

    def apply_crop(self) -> bool:
        """현재 선택된 사각 영역으로 이미지 즉시 크롭 (Enter / 더블클릭)"""
        rect = self.get_selection_image_rect()
        if rect.isEmpty() or rect.width() < 2 or rect.height() < 2 or not self.current_pixmap:
            return False

        self.push_undo()
        cropped = self.current_pixmap.copy(rect)
        self.current_pixmap = cropped
        self.pixmap_item.setPixmap(cropped)
        self.scene.setSceneRect(QRectF(cropped.rect()))
        self.clear_selection()
        self.fit_smart()
        self.is_modified = True
        self.modifiedChanged.emit(True)
        self.cropApplied.emit()
        msg = f"✂️ 이미지가 크롭되었습니다 ({rect.width()} × {rect.height()} px). Ctrl+S로 원본 저장, Ctrl+Z로 되돌리기"
        if hasattr(self.window(), 'statusBar') and self.window().statusBar():
            self.window().statusBar().showMessage(msg, 5000)
        return True

    def apply_cutout(self, orientation: str = 'vertical') -> bool:
        """선택된 사각 영역을 도려내고 나머지 이미지를 이어붙임 (구간 삭제)
        orientation: 'vertical' (위/아래 이어붙이기, 높이 축소) 또는 'horizontal' (좌/우 이어붙이기, 폭 축소)
        """
        rect = self.get_selection_image_rect()
        if rect.isEmpty() or rect.width() < 1 or rect.height() < 1 or not self.current_pixmap:
            return False

        pix = self.current_pixmap
        orig_w, orig_h = pix.width(), pix.height()

        if orientation == 'horizontal':
            left = max(0, rect.left())
            right = min(orig_w, rect.right())
            cut_w = right - left
            if cut_w <= 0 or cut_w >= orig_w:
                return False
            new_w = orig_w - cut_w
            new_h = orig_h
            new_pix = QPixmap(new_w, new_h)
            new_pix.fill(Qt.GlobalColor.transparent if pix.hasAlphaChannel() else Qt.GlobalColor.white)
            painter = QPainter(new_pix)
            if left > 0:
                painter.drawPixmap(0, 0, pix.copy(0, 0, left, orig_h))
            if right < orig_w:
                painter.drawPixmap(left, 0, pix.copy(right, 0, orig_w - right, orig_h))
            painter.end()
            msg = f"✂️ 가로 구간 삭제 완료 ({cut_w}px 제거 후 좌우 이어붙임, 새 크기: {new_w} × {new_h} px). Ctrl+S로 원본 저장, Ctrl+Z로 되돌리기"
        else:
            top = max(0, rect.top())
            bottom = min(orig_h, rect.bottom())
            cut_h = bottom - top
            if cut_h <= 0 or cut_h >= orig_h:
                return False
            new_w = orig_w
            new_h = orig_h - cut_h
            new_pix = QPixmap(new_w, new_h)
            new_pix.fill(Qt.GlobalColor.transparent if pix.hasAlphaChannel() else Qt.GlobalColor.white)
            painter = QPainter(new_pix)
            if top > 0:
                painter.drawPixmap(0, 0, pix.copy(0, 0, orig_w, top))
            if bottom < orig_h:
                painter.drawPixmap(0, top, pix.copy(0, bottom, orig_w, orig_h - bottom))
            painter.end()
            msg = f"✂️ 세로 구간 삭제 완료 ({cut_h}px 제거 후 위아래 이어붙임, 새 크기: {new_w} × {new_h} px). Ctrl+S로 원본 저장, Ctrl+Z로 되돌리기"

        self.push_undo()
        self.current_pixmap = new_pix
        self.pixmap_item.setPixmap(new_pix)
        self.scene.setSceneRect(QRectF(new_pix.rect()))
        self.clear_selection()
        self.fit_smart()
        self.is_modified = True
        self.modifiedChanged.emit(True)
        self.cropApplied.emit()
        if hasattr(self.window(), 'statusBar') and self.window().statusBar():
            self.window().statusBar().showMessage(msg, 5000)
        return True

    def save_selection_original(self):
        """선택 영역을 원본 이미지 해상도(Size) 그대로 다른 이름으로 저장"""
        rect = self.get_selection_image_rect()
        if rect.isEmpty() or not self.current_pixmap or not self.current_image_path:
            return

        cropped = self.current_pixmap.copy(rect)
        dir_name = os.path.dirname(self.current_image_path)
        base_name, ext = os.path.splitext(os.path.basename(self.current_image_path))
        if not ext:
            ext = ".jpg"
        default_name = os.path.join(dir_name, f"{base_name}_crop_original{ext}")

        filter_str = "모든 지원 이미지 (*.jpg *.jpeg *.png *.webp *.bmp);;JPEG (*.jpg *.jpeg);;PNG (*.png);;WebP (*.webp);;BMP (*.bmp);;모든 파일 (*.*)"
        default_filter = "JPEG (*.jpg *.jpeg)"
        ext_lower = ext.lower()
        if ext_lower == ".png":
            default_filter = "PNG (*.png)"
        elif ext_lower == ".webp":
            default_filter = "WebP (*.webp)"
        elif ext_lower == ".bmp":
            default_filter = "BMP (*.bmp)"

        save_path, _ = QFileDialog.getSaveFileName(
            self,
            "선택 영역 저장 (원본 해상도)",
            default_name,
            filter_str,
            default_filter
        )
        if not save_path:
            return

        save_ext = os.path.splitext(save_path)[1].lower()
        if save_ext in (".jpg", ".jpeg"):
            if cropped.hasAlphaChannel():
                bg = QPixmap(cropped.size())
                bg.fill(Qt.GlobalColor.white)
                p = QPainter(bg)
                p.drawPixmap(0, 0, cropped)
                p.end()
                ok = bg.save(save_path, "JPG", 95)
            else:
                ok = cropped.save(save_path, "JPG", 95)
        else:
            ok = cropped.save(save_path)

        if ok:
            msg = f"선택 영역(원본 크기 {rect.width()}×{rect.height()} px)이 저장되었습니다: {os.path.basename(save_path)}"
            if hasattr(self.window(), 'statusBar') and self.window().statusBar():
                self.window().statusBar().showMessage(msg, 5000)
        else:
            QMessageBox.warning(self, "저장 실패", "선택 영역을 저장하지 못했습니다.")

    def save_selection_screen(self):
        """선택 영역을 현재 화면에 보이는 해상도(Size)로 다른 이름으로 저장"""
        rect = self.get_selection_image_rect()
        if rect.isEmpty() or not self.current_pixmap or not self.current_image_path:
            return

        cropped = self.current_pixmap.copy(rect)
        sw, sh = self.get_selection_screen_size()
        scaled = cropped.scaled(
            sw, sh,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation
        )

        dir_name = os.path.dirname(self.current_image_path)
        base_name, ext = os.path.splitext(os.path.basename(self.current_image_path))
        if not ext:
            ext = ".jpg"
        default_name = os.path.join(dir_name, f"{base_name}_crop_screen_{sw}x{sh}{ext}")

        filter_str = "모든 지원 이미지 (*.jpg *.jpeg *.png *.webp *.bmp);;JPEG (*.jpg *.jpeg);;PNG (*.png);;WebP (*.webp);;BMP (*.bmp);;모든 파일 (*.*)"
        default_filter = "JPEG (*.jpg *.jpeg)"
        ext_lower = ext.lower()
        if ext_lower == ".png":
            default_filter = "PNG (*.png)"
        elif ext_lower == ".webp":
            default_filter = "WebP (*.webp)"
        elif ext_lower == ".bmp":
            default_filter = "BMP (*.bmp)"

        save_path, _ = QFileDialog.getSaveFileName(
            self,
            "선택 영역 저장 (화면에 보이는 크기)",
            default_name,
            filter_str,
            default_filter
        )
        if not save_path:
            return

        save_ext = os.path.splitext(save_path)[1].lower()
        if save_ext in (".jpg", ".jpeg"):
            if scaled.hasAlphaChannel():
                bg = QPixmap(scaled.size())
                bg.fill(Qt.GlobalColor.white)
                p = QPainter(bg)
                p.drawPixmap(0, 0, scaled)
                p.end()
                ok = bg.save(save_path, "JPG", 95)
            else:
                ok = scaled.save(save_path, "JPG", 95)
        else:
            ok = scaled.save(save_path)

        if ok:
            msg = f"선택 영역(화면 크기 {sw}×{sh} px)이 저장되었습니다: {os.path.basename(save_path)}"
            if hasattr(self.window(), 'statusBar') and self.window().statusBar():
                self.window().statusBar().showMessage(msg, 5000)
        else:
            QMessageBox.warning(self, "저장 실패", "선택 영역을 저장하지 못했습니다.")

    def copy_selection_to_clipboard(self, original: bool = True):
        """선택 영역을 클립보드로 복사 (원본 크기 또는 화면 크기)"""
        rect = self.get_selection_image_rect()
        if rect.isEmpty() or not self.current_pixmap:
            return

        cropped = self.current_pixmap.copy(rect)
        if original:
            pix = cropped
            desc = f"원본 크기 ({rect.width()}×{rect.height()} px)"
        else:
            sw, sh = self.get_selection_screen_size()
            pix = cropped.scaled(
                sw, sh,
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation
            )
            desc = f"화면 크기 ({sw}×{sh} px)"

        QApplication.clipboard().setPixmap(pix)
        msg = f"선택 영역 {desc}가 클립보드에 복사되었습니다."
        if hasattr(self.window(), 'statusBar') and self.window().statusBar():
            self.window().statusBar().showMessage(msg, 4000)

    # ------------------------------------------------------------------
    # 벡터 사각형 (Vector Rect) 조작 메서드
    # ------------------------------------------------------------------
    def set_active_rect(self, item: Optional[VectorRectItem]):
        if self.active_rect_item == item:
            return
        if self.active_rect_item and self.active_rect_item in self.rect_items:
            self.active_rect_item.is_selected = False
            self.active_rect_item.update()

        self.active_rect_item = item
        if item:
            item.is_selected = True
            item.update()
            self.current_rect_color = item.pen_color
            self.current_fill_color = item.fill_color
            self.current_rect_width = item.pen_width
            self.activeRectChanged.emit(True, item.pen_color, item.fill_color, item.pen_width)
        else:
            self.activeRectChanged.emit(False, self.current_rect_color, self.current_fill_color, self.current_rect_width)

    def set_rect_pen_color(self, color: QColor):
        self.current_rect_color = QColor(color)
        if self.active_rect_item:
            self.active_rect_item.pen_color = QColor(color)
            self.active_rect_item.update()

    def set_rect_fill_color(self, color: QColor):
        self.current_fill_color = QColor(color)
        if self.active_rect_item:
            self.active_rect_item.fill_color = QColor(color)
            self.active_rect_item.update()

    def set_rect_pen_width(self, width: int):
        self.current_rect_width = max(1, int(width))
        if self.active_rect_item:
            self.active_rect_item.pen_width = self.current_rect_width
            self.active_rect_item.update()

    def delete_active_rect(self) -> bool:
        if self.active_rect_item and self.active_rect_item in self.rect_items:
            self.scene.removeItem(self.active_rect_item)
            self.rect_items.remove(self.active_rect_item)
            self.active_rect_item = None
            self.activeRectChanged.emit(False, self.current_rect_color, self.current_fill_color, self.current_rect_width)
            self.update()
            return True
        return False

    def cancel_rects(self):
        for item in self.rect_items:
            try:
                self.scene.removeItem(item)
            except Exception:
                pass
        self.rect_items.clear()
        if hasattr(self, '_removed_rect_stack'):
            self._removed_rect_stack.clear()
        self.active_rect_item = None
        self._is_creating_rect = False
        self._rect_active_handle = HandleId.NONE
        self.activeRectChanged.emit(False, self.current_rect_color, self.current_fill_color, self.current_rect_width)
        self.update()

    def apply_rects(self) -> bool:
        """현재 그려진 모든 사각형들을 비트맵에 영구 각인 (Bake)"""
        if not self.rect_items or not self.current_pixmap:
            return False

        if hasattr(self, '_removed_rect_stack'):
            self._removed_rect_stack.clear()
        self.push_undo()
        new_pix = QPixmap(self.current_pixmap)
        painter = QPainter(new_pix)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        for item in self.rect_items:
            r = item.rect()
            if r.isEmpty() or r.width() <= 0 or r.height() <= 0:
                continue

            if item.fill_color.alpha() > 0:
                painter.setBrush(QBrush(item.fill_color))
            else:
                painter.setBrush(Qt.BrushStyle.NoBrush)

            pen = QPen(item.pen_color, float(item.pen_width), Qt.PenStyle.SolidLine)
            pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
            painter.setPen(pen)
            painter.drawRect(r)

        painter.end()

        # 벡터 아이템들 제거
        for item in self.rect_items:
            try:
                self.scene.removeItem(item)
            except Exception:
                pass
        self.rect_items.clear()
        self.active_rect_item = None
        self.activeRectChanged.emit(False, self.current_rect_color, self.current_fill_color, self.current_rect_width)

        self.current_pixmap = new_pix
        self.pixmap_item.setPixmap(new_pix)
        self.is_modified = True
        self.modifiedChanged.emit(True)
        msg = "✓ 사각형이 적용되었습니다. Ctrl+S로 원본 저장, Ctrl+Z로 되돌리기"
        if hasattr(self.window(), 'statusBar') and self.window().statusBar():
            self.window().statusBar().showMessage(msg, 5000)
        return True

    # ------------------------------------------------------------------
    # 벡터 형광펜 (Vector Highlight) 조작 메서드
    # ------------------------------------------------------------------
    def set_active_highlight(self, item: Optional[VectorHighlightItem]):
        if self.active_highlight_item == item:
            return
        if self.active_highlight_item and self.active_highlight_item in self.highlight_items:
            self.active_highlight_item.is_selected = False
            self.active_highlight_item.update()

        self.active_highlight_item = item
        if item:
            item.is_selected = True
            item.update()
            self.current_highlight_color = item.color
            self.current_highlight_opacity = item.opacity
            self.activeHighlightChanged.emit(True, item.color, item.opacity)
        else:
            self.activeHighlightChanged.emit(False, self.current_highlight_color, self.current_highlight_opacity)

    def set_highlight_color(self, color: QColor):
        self.current_highlight_color = QColor(color)
        if self.active_highlight_item:
            self.active_highlight_item.color = QColor(color)
            self.active_highlight_item.update()

    def set_highlight_opacity(self, opacity: float):
        self.current_highlight_opacity = max(0.15, min(1.0, float(opacity)))
        if self.active_highlight_item:
            self.active_highlight_item.opacity = self.current_highlight_opacity
            self.active_highlight_item.update()

    def delete_active_highlight(self) -> bool:
        if self.active_highlight_item and self.active_highlight_item in self.highlight_items:
            self.scene.removeItem(self.active_highlight_item)
            self.highlight_items.remove(self.active_highlight_item)
            self.active_highlight_item = None
            self.activeHighlightChanged.emit(False, self.current_highlight_color, self.current_highlight_opacity)
            self.update()
            return True
        return False

    def cancel_highlights(self):
        for item in self.highlight_items:
            try:
                self.scene.removeItem(item)
            except Exception:
                pass
        self.highlight_items.clear()
        if hasattr(self, '_removed_highlight_stack'):
            self._removed_highlight_stack.clear()
        self.active_highlight_item = None
        self._is_creating_highlight = False
        self._highlight_active_handle = HandleId.NONE
        self.activeHighlightChanged.emit(False, self.current_highlight_color, self.current_highlight_opacity)
        self.update()

    def apply_highlights(self) -> bool:
        """현재 그려진 모든 형광펜들을 비트맵에 영구 각인 (Multiply 블렌딩으로 텍스트 선명 투과)"""
        if not self.highlight_items or not self.current_pixmap:
            return False

        if hasattr(self, '_removed_highlight_stack'):
            self._removed_highlight_stack.clear()
        self.push_undo()
        new_pix = QPixmap(self.current_pixmap)
        painter = QPainter(new_pix)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Multiply)

        for item in self.highlight_items:
            r = item.rect()
            if r.isEmpty() or r.width() <= 0 or r.height() <= 0:
                continue

            alpha = int(255 * max(0.15, min(1.0, item.opacity)))
            fill_col = QColor(item.color.red(), item.color.green(), item.color.blue(), alpha)
            painter.fillRect(r, fill_col)

        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        painter.end()

        # 벡터 아이템들 제거
        for item in self.highlight_items:
            try:
                self.scene.removeItem(item)
            except Exception:
                pass
        self.highlight_items.clear()
        self.active_highlight_item = None
        self.activeHighlightChanged.emit(False, self.current_highlight_color, self.current_highlight_opacity)

        self.current_pixmap = new_pix
        self.pixmap_item.setPixmap(new_pix)
        self.is_modified = True
        self.modifiedChanged.emit(True)
        msg = "✓ 형광펜이 적용되었습니다. Ctrl+S로 원본 저장, Ctrl+Z로 되돌리기"
        if hasattr(self.window(), 'statusBar') and self.window().statusBar():
            self.window().statusBar().showMessage(msg, 5000)
        return True

    # ------------------------------------------------------------------
    # 마우스 커서 및 모드 관리
    # ------------------------------------------------------------------
    def _update_cursor(self, hovered_cursor: Optional[Qt.CursorShape] = None):
        if hovered_cursor is not None:
            self.setCursor(hovered_cursor)
            return

        if getattr(self, '_is_panning', False) or getattr(self, '_is_right_dragging', False):
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        elif getattr(self, '_space_pressed', False) or self.mouse_mode == "hand":
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        elif self.mouse_mode in ("select", "rect", "highlight"):
            self.setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def set_mouse_mode(self, mode: str):
        """마우스 좌클릭 모드 설정 ('hand': 화면 이동, 'select': 영역 선택, 'rect': 사각형, 'highlight': 형광펜)"""
        if mode in ("hand", "select", "rect", "highlight"):
            self.mouse_mode = mode
            self._update_cursor()
            self.mouseModeChanged.emit(mode)

    # ------------------------------------------------------------------
    # 마우스 이벤트 처리
    # ------------------------------------------------------------------
    def mousePressEvent(self, event: QMouseEvent):
        is_shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        is_alt = bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)
        is_space = getattr(self, '_space_pressed', False)
        scene_pos = self.mapToScene(event.pos())

        # 1. 패닝 조건
        want_pan = (
            event.button() == Qt.MouseButton.MiddleButton or
            (event.button() == Qt.MouseButton.LeftButton and (is_alt or is_space or (self.mouse_mode == "hand" and not is_shift)))
        )
        if want_pan:
            self._is_panning = True
            self._pan_start = event.pos()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return

        # 2. 우클릭: 상시 우클릭 드래그 준비
        if event.button() == Qt.MouseButton.RightButton:
            self._right_press_pos = event.pos()
            self._is_right_dragging = False

        # 3. 좌클릭: 사각형 모드 ('rect')
        if event.button() == Qt.MouseButton.LeftButton and self.mouse_mode == "rect":
            if not self.current_pixmap or self.current_pixmap.isNull():
                super().mousePressEvent(event)
                return

            # A. 현재 활성 사각형의 핸들 / 바디 클릭 검사
            if self.active_rect_item:
                hid = hit_test_rect(self.active_rect_item.rect(), scene_pos, self.zoom_factor, has_body=True, stroke_width=self.active_rect_item.pen_width)
                if hid in (HandleId.NW, HandleId.N, HandleId.NE, HandleId.E, HandleId.SE, HandleId.S, HandleId.SW, HandleId.W):
                    self._rect_active_handle = hid
                    self._rect_orig_rect = self.active_rect_item.rect()
                    event.accept()
                    return
                elif hid == HandleId.BODY:
                    self._rect_active_handle = HandleId.BODY
                    self._rect_move_start_scene = scene_pos
                    self._rect_orig_rect = self.active_rect_item.rect()
                    event.accept()
                    return

            # B. 다른 사각형 클릭 검사
            hit_other = None
            for item in reversed(self.rect_items):
                hid = hit_test_rect(item.rect(), scene_pos, self.zoom_factor, has_body=True, stroke_width=item.pen_width)
                if hid != HandleId.NONE:
                    hit_other = item
                    break

            if hit_other:
                self.set_active_rect(hit_other)
                self._rect_active_handle = HandleId.BODY
                self._rect_move_start_scene = scene_pos
                self._rect_orig_rect = hit_other.rect()
                event.accept()
                return

            # C. 빈 공간 클릭: 새 사각형 생성 드래그 시작 (다중 생성!)
            if hasattr(self, '_removed_rect_stack'):
                self._removed_rect_stack.clear()
            self.set_active_rect(None)
            self._is_creating_rect = True
            self._rect_start_scene = scene_pos
            new_item = VectorRectItem(
                QRectF(scene_pos, scene_pos),
                pen_color=self.current_rect_color,
                pen_width=self.current_rect_width,
                fill_color=self.current_fill_color
            )
            new_item.zoom_factor = self.zoom_factor
            self.scene.addItem(new_item)
            self.rect_items.append(new_item)
            self.set_active_rect(new_item)
            event.accept()
            return

        # 4. 좌클릭: 형광펜 모드 ('highlight')
        if event.button() == Qt.MouseButton.LeftButton and self.mouse_mode == "highlight":
            if not self.current_pixmap or self.current_pixmap.isNull():
                super().mousePressEvent(event)
                return

            # A. 현재 활성 형광펜의 핸들 / 바디 클릭 검사
            if self.active_highlight_item:
                hid = hit_test_rect(self.active_highlight_item.rect(), scene_pos, self.zoom_factor, has_body=True, stroke_width=4)
                if hid in (HandleId.NW, HandleId.N, HandleId.NE, HandleId.E, HandleId.SE, HandleId.S, HandleId.SW, HandleId.W):
                    self._highlight_active_handle = hid
                    self._highlight_orig_rect = self.active_highlight_item.rect()
                    event.accept()
                    return
                elif hid == HandleId.BODY:
                    self._highlight_active_handle = HandleId.BODY
                    self._highlight_move_start_scene = scene_pos
                    self._highlight_orig_rect = self.active_highlight_item.rect()
                    event.accept()
                    return

            # B. 다른 형광펜 클릭 검사
            hit_other = None
            for item in reversed(self.highlight_items):
                hid = hit_test_rect(item.rect(), scene_pos, self.zoom_factor, has_body=True, stroke_width=4)
                if hid != HandleId.NONE:
                    hit_other = item
                    break

            if hit_other:
                self.set_active_highlight(hit_other)
                self._highlight_active_handle = HandleId.BODY
                self._highlight_move_start_scene = scene_pos
                self._highlight_orig_rect = hit_other.rect()
                event.accept()
                return

            # C. 빈 공간 클릭: 새 형광펜 생성 드래그 시작 (다중 생성!)
            if hasattr(self, '_removed_highlight_stack'):
                self._removed_highlight_stack.clear()
            self.set_active_highlight(None)
            self._is_creating_highlight = True
            self._highlight_start_scene = scene_pos
            new_item = VectorHighlightItem(
                QRectF(scene_pos, scene_pos),
                color=self.current_highlight_color,
                opacity=self.current_highlight_opacity
            )
            new_item.zoom_factor = self.zoom_factor
            self.scene.addItem(new_item)
            self.highlight_items.append(new_item)
            self.set_active_highlight(new_item)
            event.accept()
            return

        # 4. 좌클릭: 영역 선택 / 크롭 모드 ('select' 또는 hand 모드에서 Shift 누름)
        if event.button() == Qt.MouseButton.LeftButton and (self.mouse_mode == "select" or is_shift):
            if not self.current_pixmap or self.current_pixmap.isNull():
                super().mousePressEvent(event)
                return

            # A. 기존 크롭 영역의 핸들 / 바디 클릭 검사
            if self.crop_overlay.isVisible():
                hid = hit_test_rect(self.crop_overlay.rect(), scene_pos, self.zoom_factor, has_body=True)
                if hid in (HandleId.NW, HandleId.N, HandleId.NE, HandleId.E, HandleId.SE, HandleId.S, HandleId.SW, HandleId.W):
                    self._crop_active_handle = hid
                    self._crop_orig_rect = self.crop_overlay.rect()
                    event.accept()
                    return
                elif hid == HandleId.BODY:
                    self._crop_active_handle = HandleId.BODY
                    self._crop_move_start_scene = scene_pos
                    self._crop_orig_rect = self.crop_overlay.rect()
                    event.accept()
                    return

            # B. 빈 공간 클릭: 새 크롭 영역 드래그 시작
            self.clear_selection()
            self._is_selecting = True
            self._select_start_scene = scene_pos
            self._select_end_scene = scene_pos
            event.accept()
            return

        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent):
        scene_pos = self.mapToScene(event.pos())
        is_shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)

        # 1. 패닝 드래그
        if getattr(self, '_is_panning', False):
            if getattr(self, '_space_pressed', False):
                self._did_space_drag = True
            delta = event.pos() - self._pan_start
            self._pan_start = event.pos()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            event.accept()
            return

        # 2. 우클릭 드래그 상시 패닝
        if event.buttons() & Qt.MouseButton.RightButton:
            if not getattr(self, '_is_right_dragging', False):
                if (event.pos() - getattr(self, '_right_press_pos', event.pos())).manhattanLength() > 6:
                    self._is_right_dragging = True
                    self.setCursor(Qt.CursorShape.ClosedHandCursor)
            if getattr(self, '_is_right_dragging', False):
                delta = event.pos() - self._right_press_pos
                self._right_press_pos = event.pos()
                self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
                self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
                event.accept()
                return

        # 3. 사각형 모드 조작
        if self.mouse_mode == "rect" and (event.buttons() & Qt.MouseButton.LeftButton):
            # A. 사각형 생성 중
            if getattr(self, '_is_creating_rect', False) and self.active_rect_item:
                raw_rect = QRectF(self._rect_start_scene, scene_pos).normalized()
                if is_shift:
                    side = max(raw_rect.width(), raw_rect.height())
                    dx = 1 if scene_pos.x() >= self._rect_start_scene.x() else -1
                    dy = 1 if scene_pos.y() >= self._rect_start_scene.y() else -1
                    p2 = QPointF(self._rect_start_scene.x() + dx * side, self._rect_start_scene.y() + dy * side)
                    raw_rect = QRectF(self._rect_start_scene, p2).normalized()
                self.active_rect_item.set_rect(raw_rect)
                event.accept()
                return

            # B. 사각형 핸들 리사이즈 중
            if self._rect_active_handle in (HandleId.NW, HandleId.N, HandleId.NE, HandleId.E, HandleId.SE, HandleId.S, HandleId.SW, HandleId.W) and self.active_rect_item:
                new_r = resize_rect_by_handle(self._rect_orig_rect, self._rect_active_handle, scene_pos, keep_aspect=is_shift)
                self.active_rect_item.set_rect(new_r)
                event.accept()
                return

            # C. 사각형 이동 중
            if self._rect_active_handle == HandleId.BODY and self.active_rect_item:
                delta = scene_pos - self._rect_move_start_scene
                self.active_rect_item.set_rect(self._rect_orig_rect.translated(delta))
                event.accept()
                return

        # 4. 형광펜 모드 조작
        if self.mouse_mode == "highlight" and (event.buttons() & Qt.MouseButton.LeftButton):
            # A. 형광펜 생성 중
            if getattr(self, '_is_creating_highlight', False) and self.active_highlight_item:
                raw_rect = QRectF(self._highlight_start_scene, scene_pos).normalized()
                self.active_highlight_item.set_rect(raw_rect)
                event.accept()
                return

            # B. 형광펜 핸들 리사이즈 중
            if self._highlight_active_handle in (HandleId.NW, HandleId.N, HandleId.NE, HandleId.E, HandleId.SE, HandleId.S, HandleId.SW, HandleId.W) and self.active_highlight_item:
                new_r = resize_rect_by_handle(self._highlight_orig_rect, self._highlight_active_handle, scene_pos, keep_aspect=False)
                self.active_highlight_item.set_rect(new_r)
                event.accept()
                return

            # C. 형광펜 이동 중
            if self._highlight_active_handle == HandleId.BODY and self.active_highlight_item:
                delta = scene_pos - self._highlight_move_start_scene
                self.active_highlight_item.set_rect(self._highlight_orig_rect.translated(delta))
                event.accept()
                return

        # 5. 크롭 모드 조작
        if (self.mouse_mode == "select" or is_shift) and (event.buttons() & Qt.MouseButton.LeftButton):
            img_rect = QRectF(self.current_pixmap.rect()) if self.current_pixmap else QRectF()

            # A. 크롭 핸들 리사이즈 중
            if self._crop_active_handle in (HandleId.NW, HandleId.N, HandleId.NE, HandleId.E, HandleId.SE, HandleId.S, HandleId.SW, HandleId.W):
                new_r = resize_rect_by_handle(self._crop_orig_rect, self._crop_active_handle, scene_pos, bounds=img_rect)
                self.crop_overlay.set_rect(new_r, img_rect)
                self.selectionChanged.emit(new_r)
                event.accept()
                return

            # B. 크롭 영역 통째로 이동 중
            if self._crop_active_handle == HandleId.BODY:
                delta = scene_pos - self._crop_move_start_scene
                moved = self._crop_orig_rect.translated(delta)
                if img_rect.isValid():
                    if moved.left() < img_rect.left(): moved.moveLeft(img_rect.left())
                    if moved.right() > img_rect.right(): moved.moveRight(img_rect.right())
                    if moved.top() < img_rect.top(): moved.moveTop(img_rect.top())
                    if moved.bottom() > img_rect.bottom(): moved.moveBottom(img_rect.bottom())
                self.crop_overlay.set_rect(moved, img_rect)
                self.selectionChanged.emit(moved)
                event.accept()
                return

            # C. 새 크롭 영역 드래그 중
            if getattr(self, '_is_selecting', False):
                self._select_end_scene = scene_pos
                self._update_selection_item()
                event.accept()
                return

        # 5. 마우스 호버 커서 처리 (버튼이 안 눌려 있을 때 마우스 위치 감지)
        if not event.buttons():
            if self.mouse_mode == "rect":
                if self.active_rect_item:
                    hid = hit_test_rect(self.active_rect_item.rect(), scene_pos, self.zoom_factor, has_body=True, stroke_width=self.active_rect_item.pen_width)
                    if hid != HandleId.NONE:
                        self._update_cursor(cursor_for_handle(hid))
                        event.accept()
                        return

                for item in self.rect_items:
                    hid = hit_test_rect(item.rect(), scene_pos, self.zoom_factor, has_body=True, stroke_width=item.pen_width)
                    if hid != HandleId.NONE:
                        self._update_cursor(Qt.CursorShape.PointingHandCursor)
                        event.accept()
                        return

                self._update_cursor(Qt.CursorShape.CrossCursor)
                event.accept()
                return

            elif self.mouse_mode == "highlight":
                if self.active_highlight_item:
                    hid = hit_test_rect(self.active_highlight_item.rect(), scene_pos, self.zoom_factor, has_body=True, stroke_width=4)
                    if hid != HandleId.NONE:
                        self._update_cursor(cursor_for_handle(hid))
                        event.accept()
                        return

                for item in self.highlight_items:
                    hid = hit_test_rect(item.rect(), scene_pos, self.zoom_factor, has_body=True, stroke_width=4)
                    if hid != HandleId.NONE:
                        self._update_cursor(Qt.CursorShape.PointingHandCursor)
                        event.accept()
                        return

                self._update_cursor(Qt.CursorShape.CrossCursor)
                event.accept()
                return

            elif self.mouse_mode == "select":
                if self.crop_overlay.isVisible():
                    hid = hit_test_rect(self.crop_overlay.rect(), scene_pos, self.zoom_factor, has_body=True)
                    if hid != HandleId.NONE:
                        self._update_cursor(cursor_for_handle(hid))
                        event.accept()
                        return
                self._update_cursor(Qt.CursorShape.CrossCursor)
                event.accept()
                return

        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent):
        # 1. 패닝 해제
        if getattr(self, '_is_panning', False):
            self._is_panning = False
            self._update_cursor()
            event.accept()
            return

        # 2. 우클릭 드래그 패닝 완료 시 컨텍스트 팝업 억제
        if event.button() == Qt.MouseButton.RightButton:
            if getattr(self, '_is_right_dragging', False):
                self._is_right_dragging = False
                self._suppress_next_context_menu = True
                self._update_cursor()
                event.accept()
                return

        # 3. 사각형 모드 마우스 릴리즈
        if event.button() == Qt.MouseButton.LeftButton and self.mouse_mode == "rect":
            if getattr(self, '_is_creating_rect', False):
                self._is_creating_rect = False
                if self.active_rect_item:
                    r = self.active_rect_item.rect()
                    if r.width() < 4 or r.height() < 4:
                        self.delete_active_rect()
                    else:
                        self.activeRectChanged.emit(True, self.active_rect_item.pen_color, self.active_rect_item.fill_color, self.active_rect_item.pen_width)
                self._update_cursor()
                event.accept()
                return

            if self._rect_active_handle != HandleId.NONE:
                self._rect_active_handle = HandleId.NONE
                self._update_cursor()
                event.accept()
                return

        # 4. 형광펜 모드 마우스 릴리즈
        if event.button() == Qt.MouseButton.LeftButton and self.mouse_mode == "highlight":
            if getattr(self, '_is_creating_highlight', False):
                self._is_creating_highlight = False
                if self.active_highlight_item:
                    r = self.active_highlight_item.rect()
                    if r.width() < 4 or r.height() < 4:
                        self.delete_active_highlight()
                    else:
                        self.activeHighlightChanged.emit(True, self.active_highlight_item.color, self.active_highlight_item.opacity)
                self._update_cursor()
                event.accept()
                return

            if self._highlight_active_handle != HandleId.NONE:
                self._highlight_active_handle = HandleId.NONE
                self._update_cursor()
                event.accept()
                return

        # 5. 크롭 모드 마우스 릴리즈
        if event.button() == Qt.MouseButton.LeftButton and (self.mouse_mode == "select" or getattr(self, '_is_selecting', False) or self._crop_active_handle != HandleId.NONE):
            if self._crop_active_handle != HandleId.NONE:
                self._crop_active_handle = HandleId.NONE
                self._update_cursor()
                event.accept()
                return

            if getattr(self, '_is_selecting', False):
                self._is_selecting = False
                rect = self.get_selection_image_rect()
                if rect.width() < 5 or rect.height() < 5:
                    self.clear_selection()
                else:
                    self._update_selection_item()
                    self.selectionChanged.emit(self.crop_overlay.rect())
                self._update_cursor()
                event.accept()
                return

        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event):
        if getattr(self, '_suppress_next_context_menu', False):
            self._suppress_next_context_menu = False
            event.accept()
            return
        super().contextMenuEvent(event)

    def wheelEvent(self, event: QWheelEvent):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier or self.wheel_mode == "zoom":
            delta = event.angleDelta().y()
            if delta > 0:
                self.zoom_by(1.15)
            elif delta < 0:
                self.zoom_by(1 / 1.15)
            event.accept()
        else:
            delta = event.angleDelta().y()
            if delta > 0:
                self.prevRequested.emit()
            elif delta < 0:
                self.nextRequested.emit()
            event.accept()

    def keyPressEvent(self, event):
        key = event.key()

        # 스페이스바 화면 이동 준비
        if key == Qt.Key.Key_Space:
            if not event.isAutoRepeat():
                self._space_pressed = True
                self._did_space_drag = False
                self._update_cursor()
            event.accept()
            return

        # 되돌리기 (Ctrl+Z)
        if (key == Qt.Key.Key_Z and event.modifiers() & Qt.KeyboardModifier.ControlModifier) and not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            if self.undo():
                event.accept()
                return

        # 다시 실행 (Ctrl+Y 또는 Ctrl+Shift+Z)
        if (key == Qt.Key.Key_Y and event.modifiers() & Qt.KeyboardModifier.ControlModifier) or \
           (key == Qt.Key.Key_Z and (event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)) == (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)):
            if self.redo():
                event.accept()
                return

        # 저장 (Ctrl+S)
        if key == Qt.Key.Key_S and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if self.has_selection():
                self.save_selection_original()
            else:
                self.save_current_image()
            event.accept()
            return

        # 모드 전환 단축키 (H: 이동, S: 크롭, R: 사각형, T: 형광펜 - 이미 켜진 모드 다시 누르면 이동 모드로 토글)
        if not (event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)):
            if key == Qt.Key.Key_H:
                self.set_mouse_mode("hand")
                event.accept()
                return
            elif key == Qt.Key.Key_S:
                self.set_mouse_mode("hand" if self.mouse_mode == "select" else "select")
                event.accept()
                return
            elif key == Qt.Key.Key_R:
                self.set_mouse_mode("hand" if self.mouse_mode == "rect" else "rect")
                event.accept()
                return
            elif key == Qt.Key.Key_T:
                self.set_mouse_mode("hand" if self.mouse_mode == "highlight" else "highlight")
                event.accept()
                return

        # Enter: 사각형/형광펜 적용 -> 크롭 적용 -> 그리드 모드 전환
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            did_apply = False
            if self.rect_items:
                self.apply_rects()
                did_apply = True
            if self.highlight_items:
                self.apply_highlights()
                did_apply = True
            if did_apply:
                event.accept()
                return
            elif self.has_selection():
                self.apply_crop()
                event.accept()
                return
            else:
                self.enterPressed.emit()
                event.accept()
                return

        # Delete / Backspace: 구간 삭제(Shift+Del) -> 활성 도형(사각형/형광펜) 삭제 -> 크롭 해제 -> 파일 삭제
        if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            if (event.modifiers() & Qt.KeyboardModifier.ShiftModifier) and self.has_selection():
                if self.apply_cutout('vertical'):
                    event.accept()
                    return
            if self.active_rect_item:
                self.delete_active_rect()
                event.accept()
                return
            elif self.active_highlight_item:
                self.delete_active_highlight()
                event.accept()
                return
            elif self.has_selection():
                self.clear_selection()
                event.accept()
                return
            elif key == Qt.Key.Key_Delete:
                self.deleteRequested.emit()
                event.accept()
                return

        # Esc: 도형(사각형/형광펜) 취소 -> 크롭 취소 -> 전체화면/창 닫기
        if key == Qt.Key.Key_Escape:
            did_cancel = False
            if self.rect_items:
                self.cancel_rects()
                did_cancel = True
            if self.highlight_items:
                self.cancel_highlights()
                did_cancel = True
            if did_cancel:
                event.accept()
                return
            elif self.has_selection():
                self.clear_selection()
                event.accept()
                return
            win = self.window()
            if win.isFullScreen():
                win.showMaximized()
            else:
                win.close()
            event.accept()
            return

        # 클립보드 복사 (Ctrl+C)
        if event.matches(QKeySequence.StandardKey.Copy) or (key == Qt.Key.Key_C and event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            if self.has_selection():
                self.copy_selection_to_clipboard(original=True)
                event.accept()
                return

        # 네비게이션
        if key in (Qt.Key.Key_Left, Qt.Key.Key_PageUp, Qt.Key.Key_Backspace, Qt.Key.Key_BracketLeft):
            self.prevRequested.emit()
            event.accept()
        elif key in (Qt.Key.Key_Right, Qt.Key.Key_PageDown, Qt.Key.Key_BracketRight):
            self.nextRequested.emit()
            event.accept()
        elif key == Qt.Key.Key_Plus or key == Qt.Key.Key_Equal:
            self.zoom_by(1.15)
            event.accept()
        elif key in (Qt.Key.Key_Minus, Qt.Key.Key_Underscore):
            self.zoom_by(1 / 1.15)
            event.accept()
        elif key == Qt.Key.Key_0:
            self.zoom_original()
            event.accept()
        elif key == Qt.Key.Key_1:
            self.fit_to_window()
            event.accept()
        elif key == Qt.Key.Key_F2:
            self.renameRequested.emit()
            event.accept()
        elif key == Qt.Key.Key_F11:
            win = self.window()
            if win.isFullScreen():
                win.showMaximized()
            else:
                win.showFullScreen()
            event.accept()
        else:
            super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key.Key_Space:
            if not event.isAutoRepeat():
                was_pressed = getattr(self, '_space_pressed', False)
                did_drag = getattr(self, '_did_space_drag', False)
                self._space_pressed = False
                self._did_space_drag = False
                self._update_cursor()
                if was_pressed and not did_drag:
                    self.nextRequested.emit()
            event.accept()
            return
        super().keyReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            scene_pos = self.mapToScene(event.pos())
            # 크롭 영역 내부 더블클릭 시 즉시 크롭 실행!
            if self.has_selection() and self.crop_overlay.rect().contains(scene_pos):
                self.apply_crop()
                event.accept()
                return

            # 일반 더블클릭: 100% 원본 크기 <-> 화면 맞춤 토글
            if abs(self.zoom_factor - 1.0) < 0.05:
                self.fit_to_window()
            else:
                self.zoom_original()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self.fileDropped.emit(paths)
            event.acceptProposedAction()


def _get_file_type_name(ext: str) -> str:
    """확장자에 따른 친근한 파일 유형 이름"""
    ext = ext.lower()
    types = {
        ".jpg": "JPEG 이미지",
        ".jpeg": "JPEG 이미지",
        ".png": "PNG 이미지",
        ".webp": "WebP 이미지",
        ".gif": "GIF 이미지",
        ".bmp": "BMP 이미지",
        ".ico": "아이콘 파일",
        ".svg": "SVG 벡터 그래픽",
        ".tif": "TIFF 이미지",
        ".tiff": "TIFF 이미지",
        ".heic": "HEIC 고효율 이미지",
        ".heif": "HEIF 이미지",
        ".avif": "AVIF 이미지",
        ".pdf": "PDF 문서",
        ".eps": "EPS 벡터 파일",
        ".jfif": "JPEG 이미지"
    }
    return types.get(ext, f"{ext.replace('.', '').upper()} 이미지" if ext else "파일")


def _format_file_size(size_bytes: int) -> str:
    """바이트 크기를 KB/MB 단위 문자열로 변환"""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    elif size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.2f} MB"
    else:
        return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"


class GridViewMode:
    """윈도우 탐색기 호환 그리드 뷰 모드"""
    EXTRA_LARGE = 1  # Ctrl+Shift+1: 아주 큰 아이콘 (220px)
    LARGE = 2        # Ctrl+Shift+2: 큰 아이콘 / 작은 아이콘 (130px)
    MEDIUM = 3       # Ctrl+Shift+3: 보통 아이콘 (90px)
    SMALL = 4        # Ctrl+Shift+4: 초소형 아이콘 (50px)
    LIST = 5         # Ctrl+Shift+5: 목록 모드 (List)
    DETAILS = 6      # Ctrl+Shift+6: 자세히 목록 모드 (Details)


# ----------------------------------------------------------------------
# 5. 외부 파일 드래그 앤 드롭 지원 썸네일 리스트 위젯
# ----------------------------------------------------------------------
class ThumbnailListWidget(QListWidget):
    """외부 탐색기 파일 드롭 및 키보드 단축키를 완벽 수신하는 QListWidget"""
    fileDropped = pyqtSignal(list)
    renameRequested = pyqtSignal()
    deleteRequested = pyqtSignal()
    viewModeRequested = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)

    def keyPressEvent(self, event):
        key = event.key()
        modifiers = event.modifiers()

        if (modifiers & Qt.KeyboardModifier.ControlModifier) and (modifiers & Qt.KeyboardModifier.ShiftModifier):
            mode_map = {
                Qt.Key.Key_1: 1, Qt.Key.Key_Exclam: 1,
                Qt.Key.Key_2: 2, Qt.Key.Key_At: 2,
                Qt.Key.Key_3: 3, Qt.Key.Key_NumberSign: 3,
                Qt.Key.Key_4: 4, Qt.Key.Key_Dollar: 4,
                Qt.Key.Key_5: 5, Qt.Key.Key_Percent: 5,
                Qt.Key.Key_6: 6, Qt.Key.Key_AsciiCircum: 6,
            }
            if key in mode_map:
                self.viewModeRequested.emit(mode_map[key])
                event.accept()
                return

        if key == Qt.Key.Key_F2:
            self.renameRequested.emit()
            event.accept()
            return
        elif key == Qt.Key.Key_Delete:
            self.deleteRequested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self.fileDropped.emit(paths)
            event.acceptProposedAction()
        else:
            event.ignore()


class DetailsTreeItem(QTreeWidgetItem):
    """자세히 목록용 트리 아이템: 크기(byte), 수정일(timestamp), 해상도(화소수) 기준 정확한 정렬 지원"""
    def __init__(self, strings: List[str], file_path: str, file_size: int, mtime: float, orig_w: int = 0, orig_h: int = 0):
        super().__init__(strings)
        self.file_path = file_path
        self.file_size = file_size
        self.mtime = mtime
        self.orig_w = orig_w
        self.orig_h = orig_h
        self.setData(0, Qt.ItemDataRole.UserRole, file_path)

    def __lt__(self, other):
        tree = self.treeWidget()
        if not tree:
            return super().__lt__(other)
        col = tree.sortColumn()
        if col == 1:  # 수정 날짜
            return self.mtime < other.mtime
        elif col == 3:  # 크기
            return self.file_size < other.file_size
        elif col == 4:  # 해상도 (총 화소 수 기준 정렬)
            return (self.orig_w * self.orig_h) < (other.orig_w * other.orig_h)
        return super().__lt__(other)


class DetailsTreeWidget(QTreeWidget):
    """윈도우 탐색기 '자세히' 목록 모드를 완벽 재현한 고성능 QTreeWidget"""
    fileDropped = pyqtSignal(list)
    renameRequested = pyqtSignal()
    deleteRequested = pyqtSignal()
    viewModeRequested = pyqtSignal(int)
    imageActivated = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setColumnCount(5)
        self.setHeaderLabels(["이름", "수정 날짜", "유형", "크기", "해상도"])
        self.setRootIsDecorated(False)
        self.setAlternatingRowColors(True)
        self.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
        self.setSortingEnabled(True)
        self.setIconSize(QSize(20, 20))
        self.setIndentation(0)

        header = self.header()
        header.setStretchLastSection(False)
        header.setSectionsMovable(True)
        header.resizeSection(0, 320)
        header.resizeSection(1, 150)
        header.resizeSection(2, 110)
        header.resizeSection(3, 90)
        header.resizeSection(4, 110)

        self.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.itemDoubleClicked.connect(self._on_item_double_clicked)

    def _on_item_double_clicked(self, item: QTreeWidgetItem, col: int):
        path = item.data(0, Qt.ItemDataRole.UserRole)
        if path:
            self.imageActivated.emit(path)

    def keyPressEvent(self, event):
        key = event.key()
        modifiers = event.modifiers()

        if (modifiers & Qt.KeyboardModifier.ControlModifier) and (modifiers & Qt.KeyboardModifier.ShiftModifier):
            mode_map = {
                Qt.Key.Key_1: 1, Qt.Key.Key_Exclam: 1,
                Qt.Key.Key_2: 2, Qt.Key.Key_At: 2,
                Qt.Key.Key_3: 3, Qt.Key.Key_NumberSign: 3,
                Qt.Key.Key_4: 4, Qt.Key.Key_Dollar: 4,
                Qt.Key.Key_5: 5, Qt.Key.Key_Percent: 5,
                Qt.Key.Key_6: 6, Qt.Key.Key_AsciiCircum: 6,
            }
            if key in mode_map:
                self.viewModeRequested.emit(mode_map[key])
                event.accept()
                return

        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            item = self.currentItem()
            if item:
                path = item.data(0, Qt.ItemDataRole.UserRole)
                if path:
                    self.imageActivated.emit(path)
            event.accept()
            return
        elif key == Qt.Key.Key_F2:
            self.renameRequested.emit()
            event.accept()
            return
        elif key == Qt.Key.Key_Delete:
            self.deleteRequested.emit()
            event.accept()
            return

        super().keyPressEvent(event)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self.fileDropped.emit(paths)
            event.acceptProposedAction()
        else:
            event.ignore()


# ----------------------------------------------------------------------
# 6. 썸네일 그리드 브라우저 (탐색기 4대 뷰 모드 + 좌측 폴더 탐색기 날개 바)
# ----------------------------------------------------------------------
class ThumbnailGridBrowser(QWidget):
    """윈도우 탐색기 4대 뷰 모드(큰 아이콘, 작은 아이콘, 목록, 자세히) + 좌측 탐색기 날개 바"""
    imageActivated = pyqtSignal(str)   # Enter 또는 더블클릭 시
    selectionChangedSignal = pyqtSignal(list)
    fileDropped = pyqtSignal(list)
    folderChanged = pyqtSignal(str)     # 좌측 탐색기 트리에서 폴더 클릭 시
    renameRequested = pyqtSignal()
    deleteRequested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.thumb_size = 130
        self.current_view_mode = GridViewMode.LARGE
        self.thread_pool = QThreadPool.globalInstance()
        self.thumb_signals = ThumbnailSignals()
        self.thumb_signals.ready.connect(self._on_thumb_ready)
        self.cached_thumbs: Dict[str, QPixmap] = {}
        self.cached_dims: Dict[str, Tuple[int, int]] = {}
        self._item_map: Dict[str, Tuple[QListWidgetItem, DetailsTreeItem]] = {}
        self.image_files: List[str] = []
        self._pending_folder_data: Optional[Tuple[str, List[str], Optional[str]]] = None

        # 저장된 뷰 모드 복원
        saved_mode = KSeeSettings.load().get("grid_view_mode", GridViewMode.LARGE)
        if saved_mode in (1, 2, 3, 4, 5, 6):
            self.current_view_mode = saved_mode

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # 수평 스플리터 (좌측: 탐색기 트리 날개 바, 우측: 썸네일 그리드)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(True)

        # -------------------------------------------------------------
        # 1. 좌측 날개 바: 윈도우 탐색기 폴더 트리 패널
        # -------------------------------------------------------------
        self.left_panel = QWidget()
        left_layout = QVBoxLayout(self.left_panel)
        left_layout.setContentsMargins(4, 4, 2, 4)
        left_layout.setSpacing(4)

        tree_header = QHBoxLayout()
        tree_header.setContentsMargins(4, 2, 4, 2)
        tree_title = QLabel("📁 폴더 탐색기")
        tree_title.setStyleSheet("font-weight: bold; color: #555;")
        tree_header.addWidget(tree_title, 1)

        btn_collapse = QPushButton("◀")
        btn_collapse.setToolTip("폴더 탐색기 접기/펼치기")
        btn_collapse.setFixedWidth(24)
        btn_collapse.setFixedHeight(22)
        btn_collapse.clicked.connect(self.toggle_tree_panel)
        tree_header.addWidget(btn_collapse)
        left_layout.addLayout(tree_header)

        # QFileSystemModel + QTreeView (폴더 및 드라이브만 표시)
        self.fs_model = QFileSystemModel()
        self.fs_model.setRootPath("")
        self.fs_model.setFilter(QDir.Filter.AllDirs | QDir.Filter.NoDotAndDotDot | QDir.Filter.Drives)

        self.tree_view = QTreeView()
        self.tree_view.setModel(self.fs_model)
        self.tree_view.setRootIndex(self.fs_model.index(""))
        for col in range(1, 4):
            self.tree_view.hideColumn(col)
        self.tree_view.setHeaderHidden(True)
        self.tree_view.setAnimated(True)
        self.tree_view.setIndentation(16)
        self.tree_view.clicked.connect(self._on_tree_item_clicked)
        left_layout.addWidget(self.tree_view, 1)

        self.splitter.addWidget(self.left_panel)

        # -------------------------------------------------------------
        # 2. 우측 메인 영역: 상단 툴바 + 뷰 스택 (그리드 / 자세히 목록)
        # -------------------------------------------------------------
        right_container = QWidget()
        right_layout = QVBoxLayout(right_container)
        right_layout.setContentsMargins(2, 4, 4, 4)
        right_layout.setSpacing(4)

        top_bar = QHBoxLayout()
        top_bar.setContentsMargins(6, 2, 6, 2)
        top_bar.setSpacing(6)

        self.btn_tree_toggle = QPushButton("📁 탐색기")
        self.btn_tree_toggle.setCheckable(True)
        self.btn_tree_toggle.setChecked(True)
        self.btn_tree_toggle.setToolTip("좌측 폴더 탐색기 접기/펼치기 (F4)")
        self.btn_tree_toggle.clicked.connect(self.toggle_tree_panel)
        top_bar.addWidget(self.btn_tree_toggle)

        self.path_label = QLabel("📂 폴더: ")
        self.path_label.setStyleSheet("font-weight: bold; color: #888;")
        top_bar.addWidget(self.path_label, 1)

        # 윈도우 탐색기 스타일 4대 보기 모드 버튼 그룹
        btn_style = (
            "QPushButton { padding: 3px 8px; border: 1px solid #ccc; border-radius: 4px; background: #f8f8f8; font-size: 11px; } "
            "QPushButton:hover { background: #e8e8e8; } "
            "QPushButton:checked { background: #0078d7; color: white; border-color: #005a9e; font-weight: bold; }"
        )

        self.btn_group_modes = QButtonGroup(self)
        self.btn_group_modes.setExclusive(True)

        self.btn_mode_large = QPushButton("🔲 큰 아이콘")
        self.btn_mode_large.setCheckable(True)
        self.btn_mode_large.setStyleSheet(btn_style)
        self.btn_mode_large.setToolTip("큰 아이콘 보기 (Ctrl+Shift+1)")
        self.btn_mode_large.clicked.connect(lambda: self.set_view_mode(GridViewMode.EXTRA_LARGE))
        self.btn_group_modes.addButton(self.btn_mode_large)
        top_bar.addWidget(self.btn_mode_large)

        self.btn_mode_small = QPushButton("▫️ 작은 아이콘")
        self.btn_mode_small.setCheckable(True)
        self.btn_mode_small.setStyleSheet(btn_style)
        self.btn_mode_small.setToolTip("작은 아이콘 보기 (Ctrl+Shift+2)")
        self.btn_mode_small.clicked.connect(lambda: self.set_view_mode(GridViewMode.LARGE))
        self.btn_group_modes.addButton(self.btn_mode_small)
        top_bar.addWidget(self.btn_mode_small)

        self.btn_mode_list = QPushButton("☰ 목록")
        self.btn_mode_list.setCheckable(True)
        self.btn_mode_list.setStyleSheet(btn_style)
        self.btn_mode_list.setToolTip("목록 보기 (Ctrl+Shift+5)")
        self.btn_mode_list.clicked.connect(lambda: self.set_view_mode(GridViewMode.LIST))
        self.btn_group_modes.addButton(self.btn_mode_list)
        top_bar.addWidget(self.btn_mode_list)

        self.btn_mode_details = QPushButton("📋 자세히")
        self.btn_mode_details.setCheckable(True)
        self.btn_mode_details.setStyleSheet(btn_style)
        self.btn_mode_details.setToolTip("자세히 목록 보기 (Ctrl+Shift+6)")
        self.btn_mode_details.clicked.connect(lambda: self.set_view_mode(GridViewMode.DETAILS))
        self.btn_group_modes.addButton(self.btn_mode_details)
        top_bar.addWidget(self.btn_mode_details)

        self.size_label = QLabel("크기:")
        top_bar.addWidget(self.size_label)

        self.size_slider = QSlider(Qt.Orientation.Horizontal)
        self.size_slider.setRange(50, 260)
        self.size_slider.setValue(self.thumb_size)
        self.size_slider.setFixedWidth(100)
        self.size_slider.valueChanged.connect(self._on_slider_changed)
        top_bar.addWidget(self.size_slider)

        self.count_label = QLabel("0개 항목")
        top_bar.addWidget(self.count_label)
        right_layout.addLayout(top_bar)

        # 뷰 영역 스택: 0번은 ListWidget(아이콘 및 목록 모드), 1번은 DetailsTreeWidget(자세히 모드)
        self.view_stack = QStackedWidget()

        self.list_widget = ThumbnailListWidget()
        self.list_widget.fileDropped.connect(self.fileDropped)
        self.list_widget.renameRequested.connect(self.renameRequested)
        self.list_widget.deleteRequested.connect(self.deleteRequested)
        self.list_widget.viewModeRequested.connect(self.set_view_mode)
        self.list_widget.itemDoubleClicked.connect(self._on_item_double_clicked)
        self.list_widget.itemSelectionChanged.connect(self._on_selection_changed)
        self.list_widget.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.list_widget.setSpacing(6)
        self.view_stack.addWidget(self.list_widget)

        self.details_tree = DetailsTreeWidget()
        self.details_tree.fileDropped.connect(self.fileDropped)
        self.details_tree.renameRequested.connect(self.renameRequested)
        self.details_tree.deleteRequested.connect(self.deleteRequested)
        self.details_tree.viewModeRequested.connect(self.set_view_mode)
        self.details_tree.imageActivated.connect(self.imageActivated)
        self.details_tree.itemSelectionChanged.connect(self._on_selection_changed)
        self.view_stack.addWidget(self.details_tree)

        right_layout.addWidget(self.view_stack, 1)
        self.splitter.addWidget(right_container)

        # 초기 패널 너비 배분 (좌측 탐색기 230px, 우측 메인 770px)
        self.splitter.setSizes([230, 770])
        root_layout.addWidget(self.splitter, 1)

        # 저장된 모드 적용
        self.set_view_mode(self.current_view_mode, save_config=False)

    def set_view_mode(self, mode: int, save_config: bool = True):
        """그리드 뷰 모드 전환 (1: 아주 큰 아이콘, 2: 큰/작은 아이콘, 3: 보통, 4: 소형, 5: 목록, 6: 자세히)"""
        selected_paths = self.get_selected_paths()
        current_path = None
        if self.current_view_mode == GridViewMode.DETAILS:
            cur_t = self.details_tree.currentItem()
            if cur_t:
                current_path = cur_t.data(0, Qt.ItemDataRole.UserRole)
        else:
            cur_l = self.list_widget.currentItem()
            if cur_l:
                current_path = cur_l.data(Qt.ItemDataRole.UserRole)

        self.current_view_mode = mode

        # 버튼 토글 상태 동기화
        self.btn_mode_large.blockSignals(True)
        self.btn_mode_small.blockSignals(True)
        self.btn_mode_list.blockSignals(True)
        self.btn_mode_details.blockSignals(True)
        self.btn_mode_large.setChecked(mode == GridViewMode.EXTRA_LARGE)
        self.btn_mode_small.setChecked(mode == GridViewMode.LARGE)
        self.btn_mode_list.setChecked(mode == GridViewMode.LIST)
        self.btn_mode_details.setChecked(mode == GridViewMode.DETAILS)
        self.btn_mode_large.blockSignals(False)
        self.btn_mode_small.blockSignals(False)
        self.btn_mode_list.blockSignals(False)
        self.btn_mode_details.blockSignals(False)

        if mode in (GridViewMode.EXTRA_LARGE, GridViewMode.LARGE, GridViewMode.MEDIUM, GridViewMode.SMALL):
            # 아이콘 모드 (1, 2, 3, 4)
            self.view_stack.setCurrentWidget(self.list_widget)
            self.size_label.setVisible(True)
            self.size_slider.setVisible(True)

            size_map = {
                GridViewMode.EXTRA_LARGE: 220,
                GridViewMode.LARGE: 130,
                GridViewMode.MEDIUM: 90,
                GridViewMode.SMALL: 50
            }
            target_size = size_map.get(mode, 130)
            self.thumb_size = target_size

            self.size_slider.blockSignals(True)
            self.size_slider.setValue(target_size)
            self.size_slider.blockSignals(False)

            self.list_widget.setViewMode(QListWidget.ViewMode.IconMode)
            self.list_widget.setFlow(QListWidget.Flow.LeftToRight)
            self.list_widget.setWrapping(True)
            self.list_widget.setResizeMode(QListWidget.ResizeMode.Adjust)
            self.list_widget.setMovement(QListWidget.Movement.Static)
            self.list_widget.setWordWrap(True)
            self.list_widget.setIconSize(QSize(target_size, target_size))
            self.list_widget.setGridSize(QSize(target_size + 24, target_size + 48))

            for i in range(self.list_widget.count()):
                item = self.list_widget.item(i)
                if item:
                    item.setSizeHint(QSize(target_size + 20, target_size + 42))
                    item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom)
                    p = item.data(Qt.ItemDataRole.UserRole)
                    if p in self.cached_thumbs:
                        item.setIcon(QIcon(self.cached_thumbs[p]))

        elif mode == GridViewMode.LIST:
            # 5: 목록 모드 (윈도우 탐색기 List 스타일: 공간이 허용하는 한 긴 파일명도 절대 안 잘리는 가변 열 목록)
            self.view_stack.setCurrentWidget(self.list_widget)
            self.size_label.setVisible(False)
            self.size_slider.setVisible(False)

            self.list_widget.setViewMode(QListWidget.ViewMode.ListMode)
            self.list_widget.setFlow(QListWidget.Flow.TopToBottom)
            self.list_widget.setWrapping(True)
            self.list_widget.setResizeMode(QListWidget.ResizeMode.Adjust)
            self.list_widget.setMovement(QListWidget.Movement.Static)
            self.list_widget.setWordWrap(False)
            self.list_widget.setIconSize(QSize(20, 20))
            self.list_widget.setGridSize(QSize())  # 고정 그리드 제한 해제 (동적 폭 계산)

            fm = self.list_widget.fontMetrics()
            for i in range(self.list_widget.count()):
                item = self.list_widget.item(i)
                if item:
                    tw = fm.horizontalAdvance(item.text())
                    # 최소 200px 보장, 파일명이 길면 실제 텍스트 폭 + 아이콘/여백(42px)으로 충분히 확장하여 잘림 원천 방지
                    item_w = max(200, tw + 42)
                    item.setSizeHint(QSize(item_w, 24))
                    item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                    p = item.data(Qt.ItemDataRole.UserRole)
                    if p in self.cached_thumbs:
                        item.setIcon(QIcon(self.cached_thumbs[p]))

        elif mode == GridViewMode.DETAILS:
            # 6: 자세히 목록 모드 (윈도우 탐색기 Details 스타일: 정렬 헤더 테이블)
            self.view_stack.setCurrentWidget(self.details_tree)
            self.size_label.setVisible(False)
            self.size_slider.setVisible(False)

        # 선택 항목 복원
        if selected_paths:
            self.select_paths(selected_paths)
        elif current_path:
            self.select_path(current_path)

        # 포커스 전환
        if mode == GridViewMode.DETAILS:
            self.details_tree.setFocus()
        else:
            self.list_widget.setFocus()

        if save_config:
            try:
                cfg = KSeeSettings.load()
                cfg["grid_view_mode"] = mode
                KSeeSettings.save(cfg)
            except Exception:
                pass

    def _on_tree_item_clicked(self, index):
        folder_path = self.fs_model.filePath(index)
        if folder_path and os.path.isdir(folder_path):
            self.folderChanged.emit(folder_path)

    def toggle_tree_panel(self):
        is_vis = self.left_panel.isVisible()
        self.left_panel.setVisible(not is_vis)
        self.btn_tree_toggle.setChecked(not is_vis)
        if not is_vis:
            sizes = self.splitter.sizes()
            if sizes[0] < 50:
                self.splitter.setSizes([230, max(200, sizes[1] - 230)])

    def _sync_tree_to_folder(self, folder_path: str):
        if not folder_path or not os.path.exists(folder_path):
            return
        idx = self.fs_model.index(folder_path)
        if idx.isValid():
            self.tree_view.setCurrentIndex(idx)
            self.tree_view.scrollTo(idx)
            parent = idx.parent()
            while parent.isValid():
                self.tree_view.expand(parent)
                parent = parent.parent()
            self.tree_view.expand(idx)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self.fileDropped.emit(paths)
            event.acceptProposedAction()

    def set_folder(self, folder_path: str, files: List[str], select_file: Optional[str] = None, lazy: bool = False):
        self.image_files = files
        self.path_label.setText(f"📂 {folder_path}")
        self.count_label.setText(f"{len(files)}개 이미지")
        self._pending_folder_data = (folder_path, files, select_file)

        # 만약 지연 로딩 모드이고 현재 위젯이 화면에 보이지 않는다면(단일 뷰 모드 등),
        # 수백 개 파일의 stat() 및 썸네일 생성을 Enter 키 누를 때까지 보류
        if lazy and not self.isVisible():
            return

        self._populate_folder_items()

    def ensure_loaded(self):
        """그리드 뷰로 진입할 때 아직 아이템이 로드되지 않았으면 즉시 채움"""
        if self._pending_folder_data:
            self._populate_folder_items()

    def _populate_folder_items(self):
        if not self._pending_folder_data:
            return
        folder_path, files, select_file = self._pending_folder_data
        self._pending_folder_data = None
        self.list_widget.clear()
        self.details_tree.clear()
        self._item_map.clear()

        # 좌측 폴더 트리와 위치 자동 동기화
        self._sync_tree_to_folder(folder_path)
        QTimer.singleShot(150, lambda: self._sync_tree_to_folder(folder_path))

        default_icon = self._create_placeholder_icon()
        target_list_item = None
        target_tree_item = None

        is_list_mode = (self.current_view_mode == GridViewMode.LIST)
        fm_list = self.list_widget.fontMetrics() if is_list_mode else None

        for path in files:
            p = Path(path)
            file_name = p.name

            # 1. 파일 시스템 메타데이터 획득
            try:
                st = p.stat()
                f_size = st.st_size
                mtime = st.st_mtime
                date_str = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")
                size_str = _format_file_size(f_size)
            except Exception:
                f_size = 0
                mtime = 0.0
                date_str = ""
                size_str = ""

            type_str = _get_file_type_name(p.suffix)
            dims_str = ""
            orig_w, orig_h = 0, 0
            if path in self.cached_dims:
                orig_w, orig_h = self.cached_dims[path]
                if orig_w > 0 and orig_h > 0:
                    dims_str = f"{orig_w} × {orig_h}"

            # 2. QListWidget 아이템 생성
            list_item = QListWidgetItem(file_name)
            list_item.setData(Qt.ItemDataRole.UserRole, path)
            if is_list_mode and fm_list:
                tw = fm_list.horizontalAdvance(file_name)
                list_item.setSizeHint(QSize(max(200, tw + 42), 24))
                list_item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            else:
                list_item.setSizeHint(QSize(self.thumb_size + 20, self.thumb_size + 42))
                list_item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom)

            # 3. DetailsTreeItem 생성
            tree_item = DetailsTreeItem(
                [file_name, date_str, type_str, size_str, dims_str],
                path, f_size, mtime, orig_w, orig_h
            )

            # 4. 썸네일 아이콘 적용 또는 비동기 작업 큐잉
            if path in self.cached_thumbs:
                cached_icon = QIcon(self.cached_thumbs[path])
                list_item.setIcon(cached_icon)
                tree_item.setIcon(0, cached_icon)
            else:
                list_item.setIcon(default_icon)
                tree_item.setIcon(0, default_icon)
                task = ThumbnailTask(path, max(self.thumb_size, 160), self.thumb_signals)
                self.thread_pool.start(task)

            self.list_widget.addItem(list_item)
            self.details_tree.addTopLevelItem(tree_item)
            self._item_map[path] = (list_item, tree_item)

            if select_file and path == select_file:
                target_list_item = list_item
                target_tree_item = tree_item

        # 선택 및 스크롤 동기화
        if target_list_item:
            self.list_widget.setCurrentItem(target_list_item)
            self.list_widget.scrollToItem(target_list_item)
        elif self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(0)

        if target_tree_item:
            self.details_tree.setCurrentItem(target_tree_item)
            self.details_tree.scrollToItem(target_tree_item)
        elif self.details_tree.topLevelItemCount() > 0:
            self.details_tree.setCurrentItem(self.details_tree.topLevelItem(0))

    def _create_placeholder_icon(self) -> QIcon:
        size = 32 if self.current_view_mode in (GridViewMode.LIST, GridViewMode.DETAILS) else self.thumb_size
        pix = QPixmap(size, size)
        pix.fill(QColor(235, 235, 235))
        painter = QPainter(pix)
        painter.setPen(QColor(160, 160, 160))
        painter.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, "🖼️")
        painter.end()
        return QIcon(pix)

    def _on_thumb_ready(self, file_path: str, image: QImage, orig_w: int = 0, orig_h: int = 0):
        pix = QPixmap.fromImage(image)
        self.cached_thumbs[file_path] = pix
        if orig_w > 0 and orig_h > 0:
            self.cached_dims[file_path] = (orig_w, orig_h)
        self._apply_thumb_to_item(file_path, pix, orig_w, orig_h)

    def _apply_thumb_to_item(self, file_path: str, pix: QPixmap, orig_w: int = 0, orig_h: int = 0):
        pair = self._item_map.get(file_path)
        if not pair:
            return
        list_item, tree_item = pair
        icon = QIcon(pix)
        list_item.setIcon(icon)
        tree_item.setIcon(0, icon)
        if orig_w > 0 and orig_h > 0:
            tree_item.setText(4, f"{orig_w} × {orig_h}")
            if isinstance(tree_item, DetailsTreeItem):
                tree_item.orig_w = orig_w
                tree_item.orig_h = orig_h

    def _on_slider_changed(self, val: int):
        self.thumb_size = val
        if self.current_view_mode in (GridViewMode.EXTRA_LARGE, GridViewMode.LARGE, GridViewMode.MEDIUM, GridViewMode.SMALL):
            self.list_widget.setIconSize(QSize(val, val))
            self.list_widget.setGridSize(QSize(val + 24, val + 48))
            for i in range(self.list_widget.count()):
                item = self.list_widget.item(i)
                if item:
                    item.setSizeHint(QSize(val + 20, val + 42))

    def _on_item_double_clicked(self, item: QListWidgetItem):
        path = item.data(Qt.ItemDataRole.UserRole)
        if path:
            self.imageActivated.emit(path)

    def _on_selection_changed(self):
        selected = self.get_selected_paths()
        self.selectionChangedSignal.emit(selected)

    def get_selected_paths(self) -> List[str]:
        if self.current_view_mode == GridViewMode.DETAILS:
            return [
                item.data(0, Qt.ItemDataRole.UserRole)
                for item in self.details_tree.selectedItems()
                if item and item.data(0, Qt.ItemDataRole.UserRole)
            ]
        else:
            return [
                item.data(Qt.ItemDataRole.UserRole)
                for item in self.list_widget.selectedItems()
                if item and item.data(Qt.ItemDataRole.UserRole)
            ]

    def select_path(self, file_path: str):
        if not file_path:
            return
        self.ensure_loaded()
        norm_target = os.path.normcase(os.path.abspath(file_path))

        # list_widget 동기화
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item:
                p = item.data(Qt.ItemDataRole.UserRole)
                if p and os.path.normcase(os.path.abspath(p)) == norm_target:
                    self.list_widget.setCurrentItem(item)
                    self.list_widget.scrollToItem(item)
                    break

        # details_tree 동기화
        for i in range(self.details_tree.topLevelItemCount()):
            item = self.details_tree.topLevelItem(i)
            if item:
                p = item.data(0, Qt.ItemDataRole.UserRole)
                if p and os.path.normcase(os.path.abspath(p)) == norm_target:
                    self.details_tree.setCurrentItem(item)
                    self.details_tree.scrollToItem(item)
                    break

    def select_paths(self, file_paths: List[str]):
        """여러 이미지 경로를 한 번에 선택하고 첫 번째 항목으로 스크롤"""
        self.ensure_loaded()
        norm_targets = set(os.path.normcase(os.path.abspath(p)) for p in file_paths if p)
        if not norm_targets:
            return

        # list_widget
        self.list_widget.clearSelection()
        first_list_item = None
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item:
                p = item.data(Qt.ItemDataRole.UserRole)
                if p and os.path.normcase(os.path.abspath(p)) in norm_targets:
                    item.setSelected(True)
                    if not first_list_item:
                        first_list_item = item
        if first_list_item:
            self.list_widget.setCurrentItem(first_list_item)
            self.list_widget.scrollToItem(first_list_item)

        # details_tree
        self.details_tree.clearSelection()
        first_tree_item = None
        for i in range(self.details_tree.topLevelItemCount()):
            item = self.details_tree.topLevelItem(i)
            if item:
                p = item.data(0, Qt.ItemDataRole.UserRole)
                if p and os.path.normcase(os.path.abspath(p)) in norm_targets:
                    item.setSelected(True)
                    if not first_tree_item:
                        first_tree_item = item
        if first_tree_item:
            self.details_tree.setCurrentItem(first_tree_item)
            self.details_tree.scrollToItem(first_tree_item)

    def keyPressEvent(self, event):
        key = event.key()
        modifiers = event.modifiers()

        # Ctrl + Shift + 1~6 탐색기 스타일 뷰 모드 전환
        if (modifiers & Qt.KeyboardModifier.ControlModifier) and (modifiers & Qt.KeyboardModifier.ShiftModifier):
            mode_map = {
                Qt.Key.Key_1: 1, Qt.Key.Key_Exclam: 1,
                Qt.Key.Key_2: 2, Qt.Key.Key_At: 2,
                Qt.Key.Key_3: 3, Qt.Key.Key_NumberSign: 3,
                Qt.Key.Key_4: 4, Qt.Key.Key_Dollar: 4,
                Qt.Key.Key_5: 5, Qt.Key.Key_Percent: 5,
                Qt.Key.Key_6: 6, Qt.Key.Key_AsciiCircum: 6,
            }
            if key in mode_map:
                self.set_view_mode(mode_map[key])
                event.accept()
                return

        if key == Qt.Key.Key_Escape:
            win = self.window()
            if win.isFullScreen():
                win.showMaximized()
            else:
                win.close()
            event.accept()
            return
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            selected = self.get_selected_paths()
            if selected:
                self.imageActivated.emit(selected[0])
            event.accept()
        elif key == Qt.Key.Key_F2:
            self.renameRequested.emit()
            event.accept()
        elif key == Qt.Key.Key_Delete:
            self.deleteRequested.emit()
            event.accept()
        elif key == Qt.Key.Key_A and modifiers & Qt.KeyboardModifier.ControlModifier:
            if self.current_view_mode == GridViewMode.DETAILS:
                self.details_tree.selectAll()
            else:
                self.list_widget.selectAll()
            event.accept()
        elif key == Qt.Key.Key_F4:
            self.toggle_tree_panel()
            event.accept()
        else:
            super().keyPressEvent(event)


# ----------------------------------------------------------------------
# 6. 알씨 스타일 고급 다중 이미지 인쇄 다이얼로그 (KSeePrintDialog)
# ----------------------------------------------------------------------
class KSeePrintDialog(QDialog):
    """
    선택된 N장의 이미지들을 1장에 1장 또는 여러 장(N-Up)으로 분할 배치하여
    실시간 미리보기와 함께 인쇄하는 알씨 스타일 대화상자
    """
    PAPER_SIZES = [
        ("A4 (210 × 297 mm)", QPageSize.PageSizeId.A4, (210.0, 297.0)),
        ("A3 (297 × 420 mm)", QPageSize.PageSizeId.A3, (297.0, 420.0)),
        ("B4 (250 × 353 mm)", QPageSize.PageSizeId.B4, (250.0, 353.0)),
        ("B5 (176 × 250 mm)", QPageSize.PageSizeId.B5, (176.0, 250.0)),
        ("Letter (215.9 × 279.4 mm)", QPageSize.PageSizeId.Letter, (215.9, 279.4)),
        ("Legal (215.9 × 355.6 mm)", QPageSize.PageSizeId.Legal, (215.9, 355.6)),
    ]

    LAYOUT_OPTIONS = [
        ("1장에 1장 (전체 맞춤)", 1, 1),
        ("1장에 2장 (1×2)", 1, 2),
        ("1장에 2장 (2×1)", 2, 1),
        ("1장에 4장 (2×2 알씨 표준)", 2, 2),
        ("1장에 6장 (2×3)", 2, 3),
        ("1장에 6장 (3×2)", 3, 2),
        ("1장에 8장 (2×4)", 2, 4),
        ("1장에 9장 (3×3)", 3, 3),
        ("1장에 12장 (3×4)", 3, 4),
        ("1장에 16장 (4×4)", 4, 4),
        ("사용자 지정 행/열...", -1, -1),
    ]

    def __init__(self, file_paths: List[str], current_index: int = 0, parent=None):
        super().__init__(parent)
        self.setWindowTitle("다중 이미지 인쇄 설정 & 실시간 미리보기 (K-See Print Studio)")
        self.resize(1080, 750)
        self.file_paths = file_paths
        self.total_images = len(file_paths)
        self.current_sheet_idx = 0
        self.computed_sheets: List[List[str]] = []

        self.printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        self.available_printers = QPrinterInfo.availablePrinters()
        default_p = QPrinterInfo.defaultPrinter()

        main_layout = QHBoxLayout(self)

        # 좌측 패널: 인쇄 설정 컨트롤
        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(4, 4, 4, 4)
        left_layout.setSpacing(10)

        # 1) 프린터 및 기본 설정 그룹
        grp_printer = QGroupBox("프린터 선택 및 드라이버 속성")
        f_printer = QFormLayout(grp_printer)

        prn_row = QHBoxLayout()
        self.printer_combo = QComboBox()
        def_idx = 0
        for i, pinfo in enumerate(self.available_printers):
            self.printer_combo.addItem(pinfo.printerName(), pinfo)
            if not default_p.isNull() and pinfo.printerName() == default_p.printerName():
                def_idx = i
        if self.available_printers:
            self.printer_combo.setCurrentIndex(def_idx)
        self.printer_combo.currentIndexChanged.connect(self._on_printer_changed)
        prn_row.addWidget(self.printer_combo, 1)

        btn_props = QPushButton("⚙️ 프린터 속성...")
        btn_props.setToolTip("선택한 프린터의 윈도우 네이티브 드라이버 속성 창을 엽니다.")
        btn_props.clicked.connect(self._open_native_printer_properties)
        prn_row.addWidget(btn_props)
        f_printer.addRow("프린터:", prn_row)

        copies_row = QHBoxLayout()
        self.copies_spin = QSpinBox()
        self.copies_spin.setRange(1, 999)
        self.copies_spin.setValue(1)
        copies_row.addWidget(self.copies_spin)
        f_printer.addRow("인쇄 매수:", copies_row)
        left_layout.addWidget(grp_printer)

        # 2) 용지 설정 그룹
        grp_paper = QGroupBox("용지 및 방향")
        f_paper = QFormLayout(grp_paper)

        self.paper_combo = QComboBox()
        for label, pid, dims in self.PAPER_SIZES:
            self.paper_combo.addItem(label, pid)
        self.paper_combo.currentIndexChanged.connect(self._update_preview)
        f_paper.addRow("용지 크기:", self.paper_combo)

        orient_row = QHBoxLayout()
        self.orient_portrait = QCheckBox("세로 (Portrait)")
        self.orient_portrait.setChecked(True)
        self.orient_portrait.toggled.connect(self._on_orient_toggled)
        orient_row.addWidget(self.orient_portrait)
        f_paper.addRow("용지 방향:", orient_row)

        margin_row = QHBoxLayout()
        self.margin_combo = QComboBox()
        self.margin_combo.addItems(["보통 여백 (10mm)", "좁은 여백 (5mm)", "여백 없음 (0mm)", "넓은 여백 (20mm)"])
        self.margin_combo.currentIndexChanged.connect(self._update_preview)
        margin_row.addWidget(self.margin_combo)
        f_paper.addRow("여백 설정:", margin_row)
        left_layout.addWidget(grp_paper)

        # 3) N-Up 사진 분할 배치 그룹 (알씨 핵심)
        grp_layout = QGroupBox("사진 배치 및 분할 (N-Up Multi-Page)")
        f_layout = QFormLayout(grp_layout)

        self.layout_combo = QComboBox()
        for label, r, c in self.LAYOUT_OPTIONS:
            self.layout_combo.addItem(label, (r, c))
        self.layout_combo.setCurrentIndex(0)
        self.layout_combo.currentIndexChanged.connect(self._on_layout_combo_changed)
        f_layout.addRow("분할 배치:", self.layout_combo)

        # 사용자 지정 행/열 입력 위젯 (기본 숨김)
        self.custom_grid_widget = QWidget()
        custom_grid_h = QHBoxLayout(self.custom_grid_widget)
        custom_grid_h.setContentsMargins(0, 0, 0, 0)
        custom_grid_h.addWidget(QLabel("가로(열):"))
        self.custom_cols_spin = QSpinBox()
        self.custom_cols_spin.setRange(1, 10)
        self.custom_cols_spin.setValue(2)
        self.custom_cols_spin.valueChanged.connect(self._update_preview)
        custom_grid_h.addWidget(self.custom_cols_spin)
        custom_grid_h.addWidget(QLabel("세로(행):"))
        self.custom_rows_spin = QSpinBox()
        self.custom_rows_spin.setRange(1, 10)
        self.custom_rows_spin.setValue(2)
        self.custom_rows_spin.valueChanged.connect(self._update_preview)
        custom_grid_h.addWidget(self.custom_rows_spin)
        self.custom_grid_widget.setVisible(False)
        f_layout.addRow("", self.custom_grid_widget)

        # 사진 맞춤 옵션
        self.fit_mode_combo = QComboBox()
        self.fit_mode_combo.addItems([
            "비율 유지 맞춤 (여백 남김, 잘림 없음)",
            "각 셀에 꽉 채우기 (확대 및 가장자리 자름)",
            "원본 크기 유지 (100%)"
        ])
        self.fit_mode_combo.currentIndexChanged.connect(self._update_preview)
        f_layout.addRow("크기 맞춤:", self.fit_mode_combo)

        self.chk_auto_rotate = QCheckBox("셀 비율에 맞춰 사진 자동 90도 회전 (공간 최적화)")
        self.chk_auto_rotate.setChecked(True)
        self.chk_auto_rotate.toggled.connect(self._update_preview)
        f_layout.addRow(self.chk_auto_rotate)

        self.chk_draw_border = QCheckBox("사진 둘레에 가느다란 외곽선 그리기")
        self.chk_draw_border.setChecked(False)
        self.chk_draw_border.toggled.connect(self._update_preview)
        f_layout.addRow(self.chk_draw_border)

        self.chk_print_info = QCheckBox("사진 하단에 파일명 및 날짜 인쇄")
        self.chk_print_info.setChecked(False)
        self.chk_print_info.toggled.connect(self._update_preview)
        f_layout.addRow(self.chk_print_info)
        left_layout.addWidget(grp_layout)

        left_layout.addStretch(1)

        # 하단 액션 버튼
        btn_box = QHBoxLayout()
        self.btn_pdf = QPushButton("📑 PDF로 저장...")
        self.btn_pdf.clicked.connect(self._print_to_pdf)
        btn_box.addWidget(self.btn_pdf)

        self.btn_print = QPushButton("🖨️ 인쇄 시작")
        self.btn_print.setStyleSheet("font-weight: bold; padding: 8px 16px; background-color: #0078d4; color: white;")
        self.btn_print.clicked.connect(self._do_print)
        btn_box.addWidget(self.btn_print)

        self.btn_cancel = QPushButton("닫기")
        self.btn_cancel.clicked.connect(self.reject)
        btn_box.addWidget(self.btn_cancel)
        left_layout.addLayout(btn_box)

        main_layout.addWidget(left_widget, 4)

        # 우측 패널: 실시간 대형 인쇄 미리보기 (Print Preview)
        right_widget = QWidget()
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(4, 4, 4, 4)

        preview_nav = QHBoxLayout()
        self.btn_prev_sheet = QPushButton("◀ 이전 장")
        self.btn_prev_sheet.clicked.connect(self._prev_sheet)
        preview_nav.addWidget(self.btn_prev_sheet)

        self.sheet_label = QLabel("1 / 1 장 (총 0장)")
        self.sheet_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.sheet_label.setStyleSheet("font-weight: bold; font-size: 13px;")
        preview_nav.addWidget(self.sheet_label, 1)

        self.btn_next_sheet = QPushButton("다음 장 ▶")
        self.btn_next_sheet.clicked.connect(self._next_sheet)
        preview_nav.addWidget(self.btn_next_sheet)
        right_layout.addLayout(preview_nav)

        self.preview_scroll = QScrollArea()
        self.preview_scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label = QLabel()
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_scroll.setWidget(self.preview_label)
        self.preview_scroll.setWidgetResizable(True)
        self.preview_scroll.setStyleSheet("background-color: #555;")
        right_layout.addWidget(self.preview_scroll, 1)

        main_layout.addWidget(right_widget, 6)

        # 초기 계산 및 미리보기 생성
        self._update_preview()

    def _on_printer_changed(self):
        pinfo = self.printer_combo.currentData()
        if pinfo:
            self.printer = QPrinter(pinfo, QPrinter.PrinterMode.HighResolution)
        self._update_preview()

    def _open_native_printer_properties(self):
        """Win32 DocumentPropertiesW로 프린터 제조사 고유 속성 창 호출"""
        pinfo = self.printer_combo.currentData()
        if not pinfo:
            return
        pname = pinfo.printerName()
        try:
            winspool = ctypes.WinDLL("winspool.drv")
            winspool.OpenPrinterW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p]
            winspool.OpenPrinterW.restype = wintypes.BOOL
            winspool.DocumentPropertiesW.argtypes = [
                wintypes.HWND,
                wintypes.HANDLE,
                wintypes.LPCWSTR,
                ctypes.c_void_p,
                ctypes.c_void_p,
                wintypes.DWORD
            ]
            winspool.DocumentPropertiesW.restype = ctypes.c_long
            winspool.ClosePrinter.argtypes = [wintypes.HANDLE]
            winspool.ClosePrinter.restype = wintypes.BOOL

            hPrinter = wintypes.HANDLE()
            if not winspool.OpenPrinterW(pname, ctypes.byref(hPrinter), None):
                QMessageBox.warning(self, "경고", f"프린터 '{pname}' 핸들을 열 수 없습니다.")
                return

            hwnd = int(self.winId())
            needed = winspool.DocumentPropertiesW(hwnd, hPrinter, pname, None, None, 0)
            if needed > 0:
                in_buf = (ctypes.c_byte * needed)()
                out_buf = (ctypes.c_byte * needed)()
                winspool.DocumentPropertiesW(hwnd, hPrinter, pname, in_buf, None, DM_OUT_BUFFER)
                ret = winspool.DocumentPropertiesW(
                    hwnd, hPrinter, pname, out_buf, in_buf,
                    DM_IN_PROMPT | DM_IN_BUFFER | DM_OUT_BUFFER
                )
                if ret == 1:
                    # 변경된 인쇄 설정 반영을 위해 미리보기 갱신
                    self._update_preview()
            winspool.ClosePrinter(hPrinter)
        except Exception as e:
            QMessageBox.information(self, "알림", f"프린터 속성 창 호출 중 오류: {e}")

    def _on_orient_toggled(self, checked: bool):
        self.orient_portrait.setText("세로 (Portrait)" if checked else "가로 (Landscape)")
        self._update_preview()

    def _on_layout_combo_changed(self, idx: int):
        cols, rows = self.layout_combo.currentData()
        self.custom_grid_widget.setVisible(cols == -1)
        self._update_preview()

    def _get_grid_dims(self) -> Tuple[int, int]:
        cols, rows = self.layout_combo.currentData()
        if cols == -1:
            return (self.custom_cols_spin.value(), self.custom_rows_spin.value())
        return (cols, rows)

    def _recalculate_sheets(self):
        cols, rows = self.layout_combo.currentData()
        if cols == -1:
            cols = self.custom_cols_spin.value()
            rows = self.custom_rows_spin.value()
        per_sheet = max(1, cols * rows)
        self.computed_sheets = []
        for i in range(0, len(self.file_paths), per_sheet):
            self.computed_sheets.append(self.file_paths[i:i + per_sheet])
        if not self.computed_sheets:
            self.computed_sheets = [[]]
        if self.current_sheet_idx >= len(self.computed_sheets):
            self.current_sheet_idx = max(0, len(self.computed_sheets) - 1)

    def _update_preview(self):
        self._recalculate_sheets()
        total_sheets = len(self.computed_sheets)
        self.sheet_label.setText(f"{self.current_sheet_idx + 1} / {total_sheets} 장 (선택 이미지: {self.total_images}개)")
        self.btn_prev_sheet.setEnabled(self.current_sheet_idx > 0)
        self.btn_next_sheet.setEnabled(self.current_sheet_idx < total_sheets - 1)

        # 미리보기 렌더링 (해상도 1200x800 수준의 고화질 시트)
        is_portrait = self.orient_portrait.isChecked()
        w_mm, h_mm = (210.0, 297.0) if is_portrait else (297.0, 210.0)
        scale = 3.0  # mm 당 픽셀
        sheet_w = int(w_mm * scale)
        sheet_h = int(h_mm * scale)

        pixmap = QPixmap(sheet_w, sheet_h)
        pixmap.fill(QColor(255, 255, 255))
        painter = QPainter(pixmap)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing |
            QPainter.RenderHint.SmoothPixmapTransform
        )

        # 시트 렌더링 실행
        current_images = self.computed_sheets[self.current_sheet_idx]
        self._draw_sheet(painter, sheet_w, sheet_h, current_images)
        painter.end()

        # 화면에 맞게 스케일하여 표시
        scaled = pixmap.scaled(
            self.preview_scroll.width() - 30,
            self.preview_scroll.height() - 30,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation
        )
        self.preview_label.setPixmap(scaled)

    def _draw_sheet(self, painter: QPainter, sheet_w: int, sheet_h: int, image_paths: List[str]):
        # 여백 계산
        m_idx = self.margin_combo.currentIndex()
        margin_mm = [10.0, 5.0, 0.0, 20.0][m_idx] if m_idx < 4 else 10.0
        scale = sheet_w / (210.0 if self.orient_portrait.isChecked() else 297.0)
        margin_px = int(margin_mm * scale)

        cols, rows = self.layout_combo.currentData()
        if cols == -1:
            cols = self.custom_cols_spin.value()
            rows = self.custom_rows_spin.value()

        content_rect = QRect(margin_px, margin_px, sheet_w - 2 * margin_px, sheet_h - 2 * margin_px)
        cell_w = content_rect.width() / cols
        cell_h = content_rect.height() / rows
        gap = int(2 * scale)  # 셀 간격

        for idx, img_path in enumerate(image_paths):
            if idx >= cols * rows:
                break
            r = idx // cols
            c = idx % cols
            cell_x = int(content_rect.left() + c * cell_w + gap)
            cell_y = int(content_rect.top() + r * cell_h + gap)
            target_w = int(cell_w - 2 * gap)
            target_h = int(cell_h - 2 * gap)
            cell_rect = QRect(cell_x, cell_y, target_w, target_h)

            img = QImage(img_path)
            if img.isNull():
                continue

            # 자동 회전: 각 셀의 가로/세로 비율과 사진 비율 맞춤
            cell_is_wide = cell_rect.width() > cell_rect.height()
            img_is_wide = img.width() > img.height()
            if self.chk_auto_rotate.isChecked() and (cell_is_wide != img_is_wide):
                t = QTransform()
                t.rotate(90)
                img = img.transformed(t, Qt.TransformationMode.SmoothTransformation)

            # 맞춤 모드
            fit_mode = self.fit_mode_combo.currentIndex()
            if fit_mode == 0:  # 비율 유지 맞춤
                scaled_img = img.scaled(
                    cell_rect.width(), cell_rect.height() - (20 if self.chk_print_info.isChecked() else 0),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation
                )
                dx = cell_rect.left() + (cell_rect.width() - scaled_img.width()) // 2
                dy = cell_rect.top() + (cell_rect.height() - scaled_img.height() - (20 if self.chk_print_info.isChecked() else 0)) // 2
                draw_rect = QRect(dx, dy, scaled_img.width(), scaled_img.height())
                painter.drawImage(draw_rect, scaled_img)
            elif fit_mode == 1:  # 각 셀에 꽉 채우기
                scaled_img = img.scaled(
                    cell_rect.width(), cell_rect.height(),
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation
                )
                sx = (scaled_img.width() - cell_rect.width()) // 2
                sy = (scaled_img.height() - cell_rect.height()) // 2
                draw_rect = cell_rect
                cropped = scaled_img.copy(sx, sy, cell_rect.width(), cell_rect.height())
                painter.drawImage(draw_rect, cropped)
            else:  # 원본 크기
                draw_rect = QRect(cell_rect.left(), cell_rect.top(), min(img.width(), cell_rect.width()), min(img.height(), cell_rect.height()))
                painter.drawImage(draw_rect, img)

            # 외곽선 그리기
            if self.chk_draw_border.isChecked():
                painter.setPen(QPen(QColor(180, 180, 180), 1))
                painter.drawRect(draw_rect)

            # 파일명/정보 인쇄
            if self.chk_print_info.isChecked():
                painter.setPen(QPen(QColor(60, 60, 60), 1))
                font = painter.font()
                font.setPointSize(max(7, int(3 * scale)))
                painter.setFont(font)
                info_text = Path(img_path).name
                painter.drawText(
                    QRect(cell_rect.left(), cell_rect.bottom() - 18, cell_rect.width(), 16),
                    Qt.AlignmentFlag.AlignCenter,
                    info_text
                )

    def _prev_sheet(self):
        if self.current_sheet_idx > 0:
            self.current_sheet_idx -= 1
            self._update_preview()

    def _next_sheet(self):
        if self.current_sheet_idx < len(self.computed_sheets) - 1:
            self.current_sheet_idx += 1
            self._update_preview()

    def _do_print(self):
        """실제 프린터로 출력 실행"""
        self._execute_print_pages(self.printer)
        self.accept()

    def _print_to_pdf(self):
        """PDF 파일로 내보내기/저장"""
        out_path, _ = QFileDialog.getSaveFileName(self, "PDF로 저장", "인쇄결과.pdf", "PDF 파일 (*.pdf)")
        if not out_path:
            return
        pdf_printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        pdf_printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
        pdf_printer.setOutputFileName(out_path)
        self._execute_print_pages(pdf_printer)
        QMessageBox.information(self, "완료", f"PDF 저장이 완료되었습니다:\n{out_path}")
        self.accept()

    def _execute_print_pages(self, printer: QPrinter):
        """프린터 디바이스로 각 시트를 페인팅"""
        # 용지 설정 적용
        psize_id = self.paper_combo.currentData()
        printer.setPageSize(QPageSize(psize_id))
        printer.setPageOrientation(
            QPageLayout.Orientation.Portrait if self.orient_portrait.isChecked()
            else QPageLayout.Orientation.Landscape
        )
        printer.setCopyCount(self.copies_spin.value())

        painter = QPainter(printer)
        page_rect = printer.pageRect(QPrinter.Unit.DevicePixel)
        pw = int(page_rect.width())
        ph = int(page_rect.height())

        for idx, sheet_imgs in enumerate(self.computed_sheets):
            if idx > 0:
                printer.newPage()
            self._draw_sheet(painter, pw, ph, sheet_imgs)
        painter.end()


# ----------------------------------------------------------------------
# 6-1. nomacs 스타일 파일명 변경(Rename) 다이얼로그 (KSeeRenameDialog)
# ----------------------------------------------------------------------
class KSeeRenameDialog(QDialog):
    """
    단일 뷰 및 그리드 뷰에서 F2 키를 눌렀을 때 나타나는 파일명 변경 팝업창 (nomacs 스타일)
    - 확장자를 제외한 파일명 본문(stem)이 기본 블록 선택되어 즉시 새 이름 타이핑 가능
    - Windows 파일명 금지 문자(\\ / : * ? \" < > |) 및 중복 방어
    - 확장자 누락 시 기존 확장자 자동 보전 (사용자 실수 방지)
    """
    def __init__(self, file_path: str, parent=None):
        super().__init__(parent)
        self.file_path = file_path
        self.p = Path(file_path)
        self.old_name = self.p.name
        self.new_name = self.old_name

        self.setWindowTitle("이름 바꾸기")
        self.setFixedSize(430, 160)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        # 상단 안내 레이블
        lbl_info = QLabel("새 파일 이름을 입력하세요:", self)
        lbl_info.setStyleSheet("font-weight: bold; font-size: 13px;")
        layout.addWidget(lbl_info)

        # 입력 라인에디트
        self.edit = QLineEdit(self.old_name, self)
        self.edit.setStyleSheet("padding: 7px 10px; font-size: 13px; border-radius: 4px;")
        layout.addWidget(self.edit)

        # 확장자 제외 본문(stem) 자동 블록 선택 (Windows & nomacs 표준 UX)
        stem = self.p.stem
        self.edit.setFocus()
        if stem:
            self.edit.setSelection(0, len(stem))
        else:
            self.edit.selectAll()

        # 하단 버튼 (취소, 확인)
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(8)
        btn_layout.addStretch()

        self.btn_cancel = QPushButton("취소", self)
        self.btn_cancel.setFixedWidth(85)
        self.btn_cancel.setStyleSheet("padding: 6px;")
        self.btn_cancel.clicked.connect(self.reject)
        btn_layout.addWidget(self.btn_cancel)

        self.btn_ok = QPushButton("확인", self)
        self.btn_ok.setFixedWidth(85)
        self.btn_ok.setStyleSheet("padding: 6px; font-weight: bold;")
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self._on_ok_clicked)
        btn_layout.addWidget(self.btn_ok)

        layout.addLayout(btn_layout)

    def _on_ok_clicked(self):
        name = self.edit.text().strip()
        if not name:
            QMessageBox.warning(self, "입력 오류", "파일 이름을 입력해주세요.")
            self.edit.setFocus()
            return

        # 윈도우 파일명 금지 문자 검사
        invalid_chars = r'\/:*?"<>|'
        found_invalid = [c for c in name if c in invalid_chars]
        if found_invalid:
            chars_str = " ".join(sorted(set(found_invalid)))
            QMessageBox.warning(
                self,
                "파일명 오류",
                f"파일명에는 다음 문자를 사용할 수 없습니다:\n\\ / : * ? \" < > |\n\n(입력된 금지 문자: {chars_str})"
            )
            self.edit.setFocus()
            return

        # 확장자가 없고 기존 파일에 확장자가 있는 경우 자동 보전 (사용자 실수 방어)
        if "." not in name and self.p.suffix:
            name = name + self.p.suffix

        if name == self.old_name:
            # 변경사항 없음 -> 조용히 종료
            self.reject()
            return

        parent_dir = self.p.parent
        target_path = parent_dir / name

        # 동일 폴더 내 중복 파일 방어 (윈도우 대소문자만 변경하는 경우는 허용)
        if target_path.exists() and target_path.resolve() != self.p.resolve():
            QMessageBox.warning(
                self,
                "중복 오류",
                f"같은 위치에 이미 동일한 이름의 파일이 존재합니다:\n'{name}'\n\n다른 파일 이름을 입력해주세요."
            )
            self.edit.setFocus()
            return

        self.new_name = name
        self.accept()

    def get_new_name(self) -> str:
        return self.new_name


# ----------------------------------------------------------------------
# 7. 메인 윈도우 (K-See Studio Main Application)
# ----------------------------------------------------------------------
class KSeeMainWindow(QMainWindow):
    """
    K-See Studio 메인 창
    Enter 키로 단일 뷰 <-> 썸네일 그리드 자유 전환
    ImageMagick 도구 원클릭 통합
    """
    def __init__(self, start_path: Optional[str] = None):
        super().__init__()
        self.setWindowTitle("K-See Studio (알씨 완벽 대체 무광고 뷰어 & 인쇄)")
        self.resize(1180, 780)

        # 윈도우 및 앱 아이콘 설정
        icon_path = _get_resource_dir() / "app_icon.ico"
        if icon_path.exists():
            self.setWindowIcon(QIcon(str(icon_path)))

        self.settings = KSeeSettings.load()
        self.current_folder: Optional[str] = None
        self.image_files: List[str] = []
        self.current_index: int = -1

        # 파일 시스템 실시간 감시 및 외부 파일명 변경 자동 추적 (NTFS st_ino 기반)
        self.current_image_ino: Optional[int] = None
        self.fs_watcher = QFileSystemWatcher(self)
        self.fs_watcher.directoryChanged.connect(self._on_fs_directory_changed)
        self.fs_watcher.fileChanged.connect(self._on_fs_file_changed)
        self._rename_timer = QTimer(self)
        self._rename_timer.setSingleShot(True)
        self._rename_timer.timeout.connect(self._check_current_file_renamed)

        # 중앙 위젯 스택 (0: 단일 뷰, 1: 썸네일 그리드)
        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)

        # 단일 뷰어 생성
        self.single_viewer = SingleImageViewer(self)
        self.single_viewer.enterPressed.connect(self.switch_to_grid)
        self.single_viewer.prevRequested.connect(self.show_prev_image)
        self.single_viewer.nextRequested.connect(self.show_next_image)
        self.single_viewer.deleteRequested.connect(self.delete_current_file)
        self.single_viewer.renameRequested.connect(self.rename_current_file)
        self.single_viewer.fileDropped.connect(self.handle_dropped_files)
        self.single_viewer.selectionChanged.connect(self.on_single_viewer_selection_changed)
        self.single_viewer.zoomChanged.connect(self._on_single_viewer_zoom_changed)
        self.single_viewer.modifiedChanged.connect(self._on_viewer_modified_changed)
        self.single_viewer.activeRectChanged.connect(self._on_active_rect_changed)
        self.single_viewer.cropApplied.connect(self._on_crop_applied)
        self.stack.addWidget(self.single_viewer)

        # 썸네일 그리드 생성
        self.grid_browser = ThumbnailGridBrowser(self)
        self.grid_browser.imageActivated.connect(self.open_image_from_grid)
        self.grid_browser.selectionChangedSignal.connect(self._on_grid_selection_changed)
        self.grid_browser.fileDropped.connect(self.handle_dropped_files)
        self.grid_browser.folderChanged.connect(self.load_folder)
        self.grid_browser.renameRequested.connect(self.rename_current_file)
        self.grid_browser.deleteRequested.connect(self.delete_current_file)
        self.stack.addWidget(self.grid_browser)

        # 초기 모드: 단일 뷰
        self.stack.setCurrentIndex(0)

        # UI 구성
        self._build_menu()
        self._build_toolbar()
        self._build_statusbar()
        self._apply_theme(self.settings.get("theme", "system"))

        # 드래그 앤 드롭 활성화
        self.setAcceptDrops(True)

        # 시작 경로 처리
        if start_path and os.path.exists(start_path):
            self.open_path(start_path)
        elif self.settings.get("last_folder") and os.path.isdir(self.settings.get("last_folder")):
            last_dir = self.settings.get("last_folder")
            QTimer.singleShot(0, lambda: self.load_folder(last_dir, lazy=True))

    def _build_menu(self):
        menubar = self.menuBar()

        # 파일(&F)
        file_menu = menubar.addMenu("파일(&F)")
        act_open = QAction("📂 이미지 또는 폴더 열기... (&O)", self)
        act_open.setShortcut("Ctrl+O")
        act_open.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_open.triggered.connect(self.open_file_dialog)
        file_menu.addAction(act_open)

        self.act_save_file = QAction("💾 원본 파일 저장 (Ctrl+S) (&S)", self)
        self.act_save_file.setShortcut("Ctrl+S")
        self.act_save_file.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        self.act_save_file.triggered.connect(self.save_current_file)
        file_menu.addAction(self.act_save_file)

        act_undo = QAction("↩ 되돌리기 (Ctrl+Z) (&U)", self)
        act_undo.setShortcut("Ctrl+Z")
        act_undo.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_undo.triggered.connect(self.single_viewer.undo)
        file_menu.addAction(act_undo)

        act_redo = QAction("↪ 다시 실행 (Ctrl+Y) (&Y)", self)
        act_redo.setShortcut("Ctrl+Y")
        act_redo.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_redo.triggered.connect(self.single_viewer.redo)
        file_menu.addAction(act_redo)

        file_menu.addSeparator()

        act_print = QAction("🖨️ 인쇄 (N-Up 분할 및 미리보기)... (&P)", self)
        act_print.setShortcut("Ctrl+P")
        act_print.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_print.triggered.connect(self.open_print_dialog)
        file_menu.addAction(act_print)

        file_menu.addSeparator()
        act_rename = QAction("✏️ 이름 바꾸기 (F2)... (&R)", self)
        act_rename.setShortcut("F2")
        act_rename.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_rename.triggered.connect(self.rename_current_file)
        file_menu.addAction(act_rename)

        act_delete = QAction("🗑️ 파일 삭제 (휴지통)... (&D)", self)
        act_delete.setShortcut("Delete")
        act_delete.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_delete.triggered.connect(self.delete_current_file)
        file_menu.addAction(act_delete)

        file_menu.addSeparator()
        act_exit = QAction("종료 (&X)", self)
        act_exit.setShortcut("Alt+F4")
        act_exit.triggered.connect(self.close)
        file_menu.addAction(act_exit)

        # 보기(&V)
        view_menu = menubar.addMenu("보기(&V)")
        act_toggle = QAction("▦ 그리드 ↔ 단일 뷰 전환 (Enter) (&T)", self)
        act_toggle.setShortcut("Return")
        act_toggle.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_toggle.triggered.connect(self.toggle_view_mode)
        view_menu.addAction(act_toggle)

        act_fullscreen = QAction("🖥️ 전체 화면 토글 (F11) (&F)", self)
        act_fullscreen.setShortcut("F11")
        act_fullscreen.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_fullscreen.triggered.connect(self.toggle_fullscreen)
        view_menu.addAction(act_fullscreen)

        act_tree = QAction("📁 폴더 탐색기 날개 바 토글 (F4) (&E)", self)
        act_tree.setShortcut("F4")
        act_tree.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_tree.triggered.connect(self.grid_browser.toggle_tree_panel)
        view_menu.addAction(act_tree)

        view_menu.addSeparator()
        act_v_xlarge = QAction("🔲 아주 큰 아이콘 (Ctrl+Shift+1)", self)
        act_v_xlarge.setShortcut("Ctrl+Shift+1")
        act_v_xlarge.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_v_xlarge.triggered.connect(lambda: self.set_grid_view_mode(GridViewMode.EXTRA_LARGE))
        view_menu.addAction(act_v_xlarge)

        act_v_large = QAction("▫️ 큰 아이콘 (Ctrl+Shift+2)", self)
        act_v_large.setShortcut("Ctrl+Shift+2")
        act_v_large.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_v_large.triggered.connect(lambda: self.set_grid_view_mode(GridViewMode.LARGE))
        view_menu.addAction(act_v_large)

        act_v_med = QAction("▦ 보통 아이콘 (Ctrl+Shift+3)", self)
        act_v_med.setShortcut("Ctrl+Shift+3")
        act_v_med.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_v_med.triggered.connect(lambda: self.set_grid_view_mode(GridViewMode.MEDIUM))
        view_menu.addAction(act_v_med)

        act_v_small = QAction("▪️ 작은 아이콘 (Ctrl+Shift+4)", self)
        act_v_small.setShortcut("Ctrl+Shift+4")
        act_v_small.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_v_small.triggered.connect(lambda: self.set_grid_view_mode(GridViewMode.SMALL))
        view_menu.addAction(act_v_small)

        act_v_list = QAction("☰ 목록 모드 (Ctrl+Shift+5)", self)
        act_v_list.setShortcut("Ctrl+Shift+5")
        act_v_list.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_v_list.triggered.connect(lambda: self.set_grid_view_mode(GridViewMode.LIST))
        view_menu.addAction(act_v_list)

        act_v_details = QAction("📋 자세히 목록 모드 (Ctrl+Shift+6)", self)
        act_v_details.setShortcut("Ctrl+Shift+6")
        act_v_details.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_v_details.triggered.connect(lambda: self.set_grid_view_mode(GridViewMode.DETAILS))
        view_menu.addAction(act_v_details)

        view_menu.addSeparator()
        act_prev = QAction("◀ 이전 이미지 (Alt+Left / [ )", self)
        act_prev.setShortcut("Alt+Left")
        act_prev.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_prev.triggered.connect(self.show_prev_image)
        view_menu.addAction(act_prev)

        act_next = QAction("▶ 다음 이미지 (Alt+Right / ] )", self)
        act_next.setShortcut("Alt+Right")
        act_next.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_next.triggered.connect(self.show_next_image)
        view_menu.addAction(act_next)

        view_menu.addSeparator()
        act_fit = QAction("화면에 맞춤 (&1)", self)
        act_fit.setShortcut("1")
        act_fit.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_fit.triggered.connect(self.single_viewer.fit_to_window)
        view_menu.addAction(act_fit)

        act_orig = QAction("원본 크기 (100%) (&0)", self)
        act_orig.setShortcut("0")
        act_orig.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_orig.triggered.connect(self.single_viewer.zoom_original)
        view_menu.addAction(act_orig)

        view_menu.addSeparator()
        self.menu_act_hand = QAction("✋ 마우스 화면 이동 모드 (&H)", self)
        self.menu_act_hand.setShortcut("H")
        self.menu_act_hand.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        self.menu_act_hand.setCheckable(True)
        self.menu_act_hand.triggered.connect(lambda: self.set_viewer_mouse_mode("hand"))
        view_menu.addAction(self.menu_act_hand)

        self.menu_act_select = QAction("⬚ 마우스 영역 선택/크롭 모드 (&S)", self)
        self.menu_act_select.setShortcut("S")
        self.menu_act_select.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        self.menu_act_select.setCheckable(True)
        self.menu_act_select.triggered.connect(lambda: self._toggle_viewer_mouse_mode("select"))
        view_menu.addAction(self.menu_act_select)

        self.menu_act_rect = QAction("🟥 마우스 직사각형 그리기 모드 (&R)", self)
        self.menu_act_rect.setShortcut("R")
        self.menu_act_rect.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        self.menu_act_rect.setCheckable(True)
        self.menu_act_rect.triggered.connect(lambda: self._toggle_viewer_mouse_mode("rect"))
        view_menu.addAction(self.menu_act_rect)

        self.menu_act_highlight = QAction("🖍️ 마우스 형광펜 하이라이트 모드 (&T)", self)
        self.menu_act_highlight.setShortcut("T")
        self.menu_act_highlight.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        self.menu_act_highlight.setCheckable(True)
        self.menu_act_highlight.triggered.connect(lambda: self._toggle_viewer_mouse_mode("highlight"))
        view_menu.addAction(self.menu_act_highlight)

        self.menu_mouse_group = QActionGroup(self)
        self.menu_mouse_group.addAction(self.menu_act_hand)
        self.menu_mouse_group.addAction(self.menu_act_select)
        self.menu_mouse_group.addAction(self.menu_act_rect)
        self.menu_mouse_group.addAction(self.menu_act_highlight)

        view_menu.addSeparator()
        self.menu_act_multi_instance = QAction("🗂️ 새 창으로 이미지 열기 (다중 창 허용)", self)
        self.menu_act_multi_instance.setCheckable(True)
        self.menu_act_multi_instance.setChecked(self.settings.get("allow_multi_instance", False))
        self.menu_act_multi_instance.setToolTip("체크 시 이미지를 열 때마다 새 창으로 엽니다. 체크 해제 시 기존 창에서 교체하여 엽니다 (알씨 기본값).")
        self.menu_act_multi_instance.triggered.connect(self._toggle_multi_instance)
        view_menu.addAction(self.menu_act_multi_instance)

        # 이미지 도구(&T) - ImageMagick 기능들
        tool_menu = menubar.addMenu("이미지 도구(&T)")
        act_rot_cw = QAction("↷ 시계 방향 90도 회전 (&R)", self)
        act_rot_cw.setShortcut("Ctrl+R")
        act_rot_cw.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_rot_cw.triggered.connect(lambda: self.run_rotate(90))
        tool_menu.addAction(act_rot_cw)

        act_rot_ccw = QAction("↶ 반시계 방향 90도 회전 (&L)", self)
        act_rot_ccw.setShortcut("Ctrl+Shift+R")
        act_rot_ccw.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_rot_ccw.triggered.connect(lambda: self.run_rotate(-90))
        tool_menu.addAction(act_rot_ccw)

        act_rot_180 = QAction("🔄 180도 회전", self)
        act_rot_180.triggered.connect(lambda: self.run_rotate(180))
        tool_menu.addAction(act_rot_180)

        tool_menu.addSeparator()
        act_comp = QAction("📦 997KB 이하로 맞춤 압축 (ImageMagick) (&C)", self)
        act_comp.setShortcut("Ctrl+K")
        act_comp.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_comp.triggered.connect(self.run_compress_extent)
        tool_menu.addAction(act_comp)

        act_resize = QAction("📐 가로 1024px로 리사이즈 (비율 유지) (&S)", self)
        act_resize.setShortcut("Ctrl+E")
        act_resize.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_resize.triggered.connect(self.run_resize_width)
        tool_menu.addAction(act_resize)

        act_border = QAction("🔲 테두리(1px) 넣기 (&B)", self)
        act_border.setShortcut("Ctrl+B")
        act_border.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        act_border.triggered.connect(self.run_add_border)
        tool_menu.addAction(act_border)

        tool_menu.addSeparator()
        act_to_jpg = QAction("🖼️ PNG/HEIC → JPG 일괄 변환 (흰색 배경 채움)", self)
        act_to_jpg.triggered.connect(self.run_convert_jpg)
        tool_menu.addAction(act_to_jpg)

        act_jpeg_to_jpg = QAction("🖼️ .jpeg ➔ .jpg 확장자 일괄 변경 (&J)", self)
        act_jpeg_to_jpg.triggered.connect(self.run_jpeg_to_jpg)
        tool_menu.addAction(act_jpeg_to_jpg)

        act_eps = QAction("📄 EPS → PDF 변환 (Ghostscript/Magick)", self)
        act_eps.triggered.connect(self.run_eps_to_pdf)
        tool_menu.addAction(act_eps)

        # 테마(&S)
        theme_menu = menubar.addMenu("테마(&S)")
        act_sys = QAction("🖥️ 윈도우 시스템 기본", self)
        act_sys.triggered.connect(lambda: self._apply_theme("system"))
        theme_menu.addAction(act_sys)

        act_light = QAction("☀️ 라이트 모드", self)
        act_light.triggered.connect(lambda: self._apply_theme("light"))
        theme_menu.addAction(act_light)

        act_dark = QAction("🌙 다크 모드", self)
        act_dark.triggered.connect(lambda: self._apply_theme("dark"))
        theme_menu.addAction(act_dark)

        # 도움말(&H)
        help_menu = menubar.addMenu("도움말(&H)")
        act_about = QAction("ℹ️ K-See Studio 정보", self)
        act_about.triggered.connect(self.show_about)
        help_menu.addAction(act_about)

    def _build_toolbar(self):
        # -------------------------------------------------------------
        # 1행: 기본 탐색 & 보기 모드 툴바 (2단 툴바로 창 비최대화 시 숨김 방지)
        # -------------------------------------------------------------
        self.toolbar_main = QToolBar("기본 툴바", self)
        self.toolbar_main.setMovable(False)
        self.toolbar_main.setIconSize(QSize(18, 18))
        self.addToolBar(self.toolbar_main)

        # 핵심 빠른 실행 버튼들
        btn_open = QAction("📂 열기", self)
        btn_open.triggered.connect(self.open_file_dialog)
        self.toolbar_main.addAction(btn_open)

        self.btn_save_toolbar = QAction("💾 저장", self)
        self.btn_save_toolbar.setToolTip("수정된 이미지 원본 덮어쓰기 저장 (Ctrl+S)")
        self.btn_save_toolbar.triggered.connect(self.save_current_file)
        self.toolbar_main.addAction(self.btn_save_toolbar)

        self.btn_undo_toolbar = QAction("↩ 되돌리기", self)
        self.btn_undo_toolbar.setToolTip("직전 작업 되돌리기 (Ctrl+Z)")
        self.btn_undo_toolbar.triggered.connect(self.single_viewer.undo)
        self.toolbar_main.addAction(self.btn_undo_toolbar)

        self.btn_redo_toolbar = QAction("↪ 다시실행", self)
        self.btn_redo_toolbar.setToolTip("되돌린 작업 다시 실행 (Ctrl+Y)")
        self.btn_redo_toolbar.triggered.connect(self.single_viewer.redo)
        self.toolbar_main.addAction(self.btn_redo_toolbar)

        self.toolbar_main.addSeparator()

        self.btn_prev = QAction("◀ 이전", self)
        self.btn_prev.setToolTip("같은 폴더의 이전 이미지 보기 (← / Backspace / [ )")
        self.btn_prev.triggered.connect(self.show_prev_image)
        self.toolbar_main.addAction(self.btn_prev)

        self.btn_next = QAction("다음 ▶", self)
        self.btn_next.setToolTip("같은 폴더의 다음 이미지 보기 (→ / Space / ] )")
        self.btn_next.triggered.connect(self.show_next_image)
        self.toolbar_main.addAction(self.btn_next)

        self.toolbar_main.addSeparator()

        self.btn_mode_toggle = QAction("▦ 그리드 모드 (Enter)", self)
        self.btn_mode_toggle.triggered.connect(self.toggle_view_mode)
        self.toolbar_main.addAction(self.btn_mode_toggle)

        btn_rename = QAction("✏️ 이름 변경 (F2)", self)
        btn_rename.setToolTip("선택한 파일의 이름 변경 (F2)")
        btn_rename.triggered.connect(self.rename_current_file)
        self.toolbar_main.addAction(btn_rename)

        btn_print = QAction("🖨️ 인쇄 (Ctrl+P)", self)
        btn_print.triggered.connect(self.open_print_dialog)
        self.toolbar_main.addAction(btn_print)

        # 1행 우측 스페이서 및 테마 토글 버튼
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.toolbar_main.addWidget(spacer)

        self.btn_multi_instance = QAction("🗂️ 다중 창", self)
        self.btn_multi_instance.setCheckable(True)
        self.btn_multi_instance.setChecked(self.settings.get("allow_multi_instance", False))
        self.btn_multi_instance.setToolTip("새 창으로 이미지 열기 (다중 창 허용)\n• 켜짐(체크): 이미지를 열 때마다 새 창으로 엽니다.\n• 꺼짐(해제): 기존 창에서 사진을 교체하여 엽니다 (알씨 기본값).")
        self.btn_multi_instance.triggered.connect(self._toggle_multi_instance)
        self.toolbar_main.addAction(self.btn_multi_instance)
        self._update_multi_instance_ui(self.settings.get("allow_multi_instance", False))

        self.btn_theme_toggle = QAction("☀️/🌙", self)
        self.btn_theme_toggle.setToolTip("다크/라이트 테마 즉시 전환")
        self.btn_theme_toggle.triggered.connect(self._toggle_theme_quick)
        self.toolbar_main.addAction(self.btn_theme_toggle)

        # -------------------------------------------------------------
        # 2행 줄바꿈: 이미지 도구 & 배율 조절 툴바
        # -------------------------------------------------------------
        self.addToolBarBreak()

        self.toolbar_tools = QToolBar("이미지 도구 툴바", self)
        self.toolbar_tools.setMovable(False)
        self.toolbar_tools.setIconSize(QSize(18, 18))
        self.addToolBar(self.toolbar_tools)

        btn_rot_ccw = QAction("↶ 90°", self)
        btn_rot_ccw.setToolTip("반시계 방향 90도 회전")
        btn_rot_ccw.triggered.connect(lambda: self.run_rotate(-90))
        self.toolbar_tools.addAction(btn_rot_ccw)

        btn_rot_cw = QAction("↷ 90°", self)
        btn_rot_cw.setToolTip("시계 방향 90도 회전")
        btn_rot_cw.triggered.connect(lambda: self.run_rotate(90))
        self.toolbar_tools.addAction(btn_rot_cw)

        self.toolbar_tools.addSeparator()

        btn_comp = QAction("📦 997KB 압축", self)
        btn_comp.setToolTip("선택한 이미지를 997KB 이하로 고품질 압축하여 compressed/ 폴더에 저장")
        btn_comp.triggered.connect(self.run_compress_extent)
        self.toolbar_tools.addAction(btn_comp)

        btn_resize = QAction("📐 1024px 리사이즈", self)
        btn_resize.setToolTip("가로 해상도 1024px로 리사이즈(비율 유지)하여 _resized 접미어로 저장")
        btn_resize.triggered.connect(self.run_resize_width)
        self.toolbar_tools.addAction(btn_resize)

        btn_border = QAction("🔲 테두리", self)
        btn_border.setToolTip("1px 연회색 테두리를 넣어 bordered/ 폴더에 저장")
        btn_border.triggered.connect(self.run_add_border)
        self.toolbar_tools.addAction(btn_border)

        btn_jpeg_to_jpg = QAction("🖼️ jpeg➔jpg", self)
        btn_jpeg_to_jpg.setToolTip("선택한(또는 폴더 내의) .jpeg 확장자를 .jpg로 즉시 변경")
        btn_jpeg_to_jpg.triggered.connect(self.run_jpeg_to_jpg)
        self.toolbar_tools.addAction(btn_jpeg_to_jpg)

        self.toolbar_tools.addSeparator()

        btn_fit = QAction("맞춤", self)
        btn_fit.triggered.connect(self.single_viewer.fit_to_window)
        self.toolbar_tools.addAction(btn_fit)

        btn_orig = QAction("100%", self)
        btn_orig.triggered.connect(self.single_viewer.zoom_original)
        self.toolbar_tools.addAction(btn_orig)

        self.toolbar_tools.addSeparator()

        self.act_mode_hand = QAction("✋ 이동 (H)", self)
        self.act_mode_hand.setCheckable(True)
        self.act_mode_hand.setToolTip("마우스 좌클릭 화면 스크롤/이동 모드 (단축키: H / 우클릭 드래그는 상시 이동)")
        self.act_mode_hand.triggered.connect(lambda: self.set_viewer_mouse_mode("hand"))
        self.toolbar_tools.addAction(self.act_mode_hand)

        self.act_mode_select = QAction("⬚ 크롭 (S)", self)
        self.act_mode_select.setCheckable(True)
        self.act_mode_select.setToolTip("마우스 좌클릭 영역 선택 및 8핸들 크롭 모드 (단축키: S / 더블클릭 또는 Enter: 즉시 크롭)")
        self.act_mode_select.triggered.connect(lambda: self._toggle_viewer_mouse_mode("select"))
        self.toolbar_tools.addAction(self.act_mode_select)

        self.btn_crop_apply = QAction("✂️ 크롭 적용 (Enter)", self)
        self.btn_crop_apply.setToolTip("선택한 영역으로 이미지 즉시 자르기 (Enter / 더블클릭)")
        self.btn_crop_apply.triggered.connect(self._on_crop_apply_triggered)
        self.toolbar_tools.addAction(self.btn_crop_apply)

        self.btn_cutout_apply = QAction("✂️ 구간 삭제 (Shift+Del)", self)
        self.btn_cutout_apply.setToolTip("선택한 세로 구간을 도려내고 위/아래를 당겨서 이어붙이기 (단축키: Shift+Delete)")
        self.btn_cutout_apply.triggered.connect(self._on_cutout_apply_triggered)
        self.toolbar_tools.addAction(self.btn_cutout_apply)

        self.act_mode_rect = QAction("🟥 사각형 (R)", self)
        self.act_mode_rect.setCheckable(True)
        self.act_mode_rect.setToolTip("마우스 좌클릭 직사각형 그리기 모드 (단축키: R / 다중 생성 | Shift: 정사각형)")
        self.act_mode_rect.triggered.connect(lambda: self._toggle_viewer_mouse_mode("rect"))
        self.toolbar_tools.addAction(self.act_mode_rect)

        self.act_mode_highlight = QAction("🖍️ 형광펜 (T)", self)
        self.act_mode_highlight.setCheckable(True)
        self.act_mode_highlight.setToolTip("마우스 좌클릭 반투명 형광펜 모드 (단축키: T / 다중 생성 | 텍스트 선명 투과)")
        self.act_mode_highlight.triggered.connect(lambda: self._toggle_viewer_mouse_mode("highlight"))
        self.toolbar_tools.addAction(self.act_mode_highlight)

        self.mouse_mode_group = QActionGroup(self)
        self.mouse_mode_group.addAction(self.act_mode_hand)
        self.mouse_mode_group.addAction(self.act_mode_select)
        self.mouse_mode_group.addAction(self.act_mode_rect)
        self.mouse_mode_group.addAction(self.act_mode_highlight)

        # -------------------------------------------------------------
        # 3행 줄바꿈: 사각형 전용 설정 툴바 (도형 속성 바)
        # -------------------------------------------------------------
        self.addToolBarBreak()
        self.toolbar_rect = QToolBar("사각형 속성 도구", self)
        self.toolbar_rect.setMovable(False)
        self.toolbar_rect.setIconSize(QSize(16, 16))
        self.addToolBar(self.toolbar_rect)

        lbl_rect_title = QLabel(" 🟥 사각형 속성: ")
        lbl_rect_title.setStyleSheet("font-weight: bold; color: #ff4d4f;")
        self.toolbar_rect.addWidget(lbl_rect_title)

        self.btn_rect_pen_color = QPushButton("🔴 테두리 색상")
        self.btn_rect_pen_color.setToolTip("사각형 테두리 색상 선택 (기본: 빨간색)")
        self.btn_rect_pen_color.setStyleSheet("border-bottom: 3px solid red; font-weight: bold; padding: 3px 8px;")
        self.btn_rect_pen_color.clicked.connect(self._choose_rect_pen_color)
        self.toolbar_rect.addWidget(self.btn_rect_pen_color)

        self.btn_rect_fill_color = QPushButton("⬜ 채우기 없음")
        self.btn_rect_fill_color.setToolTip("사각형 내부 채우기 색상 선택 (기본: 없음)")
        self.btn_rect_fill_color.setStyleSheet("padding: 3px 8px;")
        self.btn_rect_fill_color.clicked.connect(self._choose_rect_fill_color)
        self.toolbar_rect.addWidget(self.btn_rect_fill_color)

        lbl_w = QLabel("  굵기: ")
        self.toolbar_rect.addWidget(lbl_w)

        self.combo_rect_width = QComboBox()
        for w_val in (1, 2, 3, 5, 8, 12, 16, 24):
            self.combo_rect_width.addItem(f"{w_val}px", w_val)
        self.combo_rect_width.setCurrentIndex(3)  # 5px (기본)
        self.combo_rect_width.currentIndexChanged.connect(self._on_rect_width_combo_changed)
        self.toolbar_rect.addWidget(self.combo_rect_width)

        self.toolbar_rect.addSeparator()

        btn_apply_rect = QPushButton("✓ 사각형 적용 (Enter)")
        btn_apply_rect.setToolTip("그려진 모든 사각형을 이미지에 영구 반영 (Enter)")
        btn_apply_rect.setStyleSheet("background-color: #0078D4; color: white; font-weight: bold; padding: 3px 10px;")
        btn_apply_rect.clicked.connect(self.single_viewer.apply_rects)
        self.toolbar_rect.addWidget(btn_apply_rect)

        btn_cancel_rect = QPushButton("❌ 취소 (Esc)")
        btn_cancel_rect.setToolTip("미적용 사각형 전체 취소 (Esc)")
        btn_cancel_rect.clicked.connect(self.single_viewer.cancel_rects)
        self.toolbar_rect.addWidget(btn_cancel_rect)

        btn_del_rect = QPushButton("🗑️ 선택 삭제 (Del)")
        btn_del_rect.setToolTip("현재 선택된 사각형만 삭제 (Delete)")
        btn_del_rect.clicked.connect(self.single_viewer.delete_active_rect)
        self.toolbar_rect.addWidget(btn_del_rect)

        self.toolbar_rect.hide()

        # -------------------------------------------------------------
        # 3행 나란히: 형광펜 전용 설정 툴바 (하이라이트 속성 바)
        # -------------------------------------------------------------
        self.toolbar_highlight = QToolBar("형광펜 속성 도구", self)
        self.toolbar_highlight.setMovable(False)
        self.toolbar_highlight.setIconSize(QSize(16, 16))
        self.addToolBar(self.toolbar_highlight)

        lbl_hl_title = QLabel(" 🖍️ 형광펜 속성: ")
        lbl_hl_title.setStyleSheet("font-weight: bold; color: #d97706;")
        self.toolbar_highlight.addWidget(lbl_hl_title)

        self.hl_color_buttons = {}
        hl_presets = [
            ("yellow", "🟡 노랑", QColor(255, 235, 59)),
            ("green", "🟢 연두", QColor(134, 239, 172)),
            ("pink", "🌸 핑크", QColor(244, 114, 182)),
            ("cyan", "🔵 하늘", QColor(56, 189, 248)),
            ("orange", "🟠 주황", QColor(251, 146, 60)),
        ]
        for key, label, col in hl_presets:
            btn = QPushButton(label)
            btn.setToolTip(f"형광 {label.split()[-1]} 하이라이트 색상")
            btn.setStyleSheet(f"border-bottom: 3px solid {col.name()}; font-weight: bold; padding: 3px 6px;")
            btn.clicked.connect(lambda checked, c=col: self._on_hl_preset_clicked(c))
            self.toolbar_highlight.addWidget(btn)
            self.hl_color_buttons[col.name().lower()] = btn

        self.btn_hl_custom_color = QPushButton("🎨 기타 색상...")
        self.btn_hl_custom_color.setToolTip("기타 형광펜 색상 직접 선택")
        self.btn_hl_custom_color.setStyleSheet("padding: 3px 8px;")
        self.btn_hl_custom_color.clicked.connect(self._choose_hl_custom_color)
        self.toolbar_highlight.addWidget(self.btn_hl_custom_color)

        lbl_hl_op = QLabel("  농도: ")
        self.toolbar_highlight.addWidget(lbl_hl_op)

        self.combo_hl_opacity = QComboBox()
        self.combo_hl_opacity.addItem("50% (은은하게)", 0.50)
        self.combo_hl_opacity.addItem("70% (표준)", 0.70)
        self.combo_hl_opacity.addItem("85% (선명하게)", 0.85)
        self.combo_hl_opacity.addItem("95% (진하게)", 0.95)
        self.combo_hl_opacity.setCurrentIndex(1)  # 70% 기본
        self.combo_hl_opacity.currentIndexChanged.connect(self._on_hl_opacity_combo_changed)
        self.toolbar_highlight.addWidget(self.combo_hl_opacity)

        self.toolbar_highlight.addSeparator()

        btn_apply_hl = QPushButton("✓ 형광펜 적용 (Enter)")
        btn_apply_hl.setToolTip("그려진 모든 형광펜을 이미지에 영구 반영 (Enter)")
        btn_apply_hl.setStyleSheet("background-color: #0078D4; color: white; font-weight: bold; padding: 3px 10px;")
        btn_apply_hl.clicked.connect(self.single_viewer.apply_highlights)
        self.toolbar_highlight.addWidget(btn_apply_hl)

        btn_cancel_hl = QPushButton("❌ 취소 (Esc)")
        btn_cancel_hl.setToolTip("미적용 형광펜 전체 취소 (Esc)")
        btn_cancel_hl.clicked.connect(self.single_viewer.cancel_highlights)
        self.toolbar_highlight.addWidget(btn_cancel_hl)

        btn_del_hl = QPushButton("🗑️ 선택 삭제 (Del)")
        btn_del_hl.setToolTip("현재 선택된 형광펜만 삭제 (Delete)")
        btn_del_hl.clicked.connect(self.single_viewer.delete_active_highlight)
        self.toolbar_highlight.addWidget(btn_del_hl)

        self.toolbar_highlight.hide()

        # 기본 노란색 프리셋 강조 초기화
        self._highlight_selected_hl_color_btn(QColor(255, 235, 59))

        # 초기 모드 적용 (기본값: 항상 'hand' 이동 모드로 시작하여 형광펜/도형 속성 바가 디폴트로 노출되지 않도록 보장)
        self.set_viewer_mouse_mode("hand")

        self.single_viewer.mouseModeChanged.connect(self._on_mouse_mode_changed)
        self.single_viewer.activeHighlightChanged.connect(self._on_active_highlight_changed)

    def _choose_rect_pen_color(self):
        cur = self.single_viewer.current_rect_color
        color = QColorDialog.getColor(cur, self, "사각형 테두리 색상 선택")
        if color.isValid():
            self.single_viewer.set_rect_pen_color(color)
            self.btn_rect_pen_color.setStyleSheet(f"border-bottom: 3px solid {color.name()}; font-weight: bold;")

    def _choose_rect_fill_color(self):
        menu = QMenu(self)
        act_none = menu.addAction("⬜ 채우기 없음 (투명)")
        act_none.triggered.connect(lambda: self._set_rect_fill(QColor(0, 0, 0, 0), "없음"))
        menu.addSeparator()
        act_red_semi = menu.addAction("🔴 반투명 빨강 (30%)")
        act_red_semi.triggered.connect(lambda: self._set_rect_fill(QColor(255, 0, 0, 80), "반투명 빨강"))
        act_yellow_semi = menu.addAction("🟡 반투명 노랑 (30%)")
        act_yellow_semi.triggered.connect(lambda: self._set_rect_fill(QColor(255, 255, 0, 80), "반투명 노랑"))
        act_white = menu.addAction("⚪ 불투명 흰색")
        act_white.triggered.connect(lambda: self._set_rect_fill(QColor(255, 255, 255, 255), "흰색"))
        menu.addSeparator()
        act_custom = menu.addAction("🎨 기타 색상 직접 선택...")
        act_custom.triggered.connect(self._choose_rect_fill_custom)
        menu.exec(self.btn_rect_fill_color.mapToGlobal(QPoint(0, self.btn_rect_fill_color.height())))

    def _set_rect_fill(self, color: QColor, label: str):
        self.single_viewer.set_rect_fill_color(color)
        self.btn_rect_fill_color.setText(f"채우기: {label}")

    def _choose_rect_fill_custom(self):
        cur = self.single_viewer.current_fill_color
        color = QColorDialog.getColor(cur, self, "채우기 색상 선택", QColorDialog.ColorDialogOption.ShowAlphaChannel)
        if color.isValid():
            self.single_viewer.set_rect_fill_color(color)
            self.btn_rect_fill_color.setText("채우기: 사용자 지정")

    def _on_rect_width_combo_changed(self, idx: int):
        val = self.combo_rect_width.currentData()
        if val:
            self.single_viewer.set_rect_pen_width(val)

    def _on_active_rect_changed(self, has_active: bool, pen_color: QColor, fill_color: QColor, pen_width: int):
        txt = f"{pen_width}px"
        idx = self.combo_rect_width.findText(txt)
        if idx >= 0:
            self.combo_rect_width.blockSignals(True)
            self.combo_rect_width.setCurrentIndex(idx)
            self.combo_rect_width.blockSignals(False)
        self.btn_rect_pen_color.setStyleSheet(f"border-bottom: 3px solid {pen_color.name()}; font-weight: bold;")
        if fill_color.alpha() == 0:
            self.btn_rect_fill_color.setText("⬜ 채우기 없음")
        else:
            self.btn_rect_fill_color.setText("채우기 설정됨")

    def _on_hl_preset_clicked(self, color: QColor):
        self.single_viewer.set_highlight_color(color)
        self._highlight_selected_hl_color_btn(color)

    def _highlight_selected_hl_color_btn(self, color: QColor):
        c_name = color.name().lower()
        for k, btn in getattr(self, 'hl_color_buttons', {}).items():
            if k == c_name:
                btn.setStyleSheet(f"border: 2px solid #0078D4; border-bottom: 3px solid {color.name()}; font-weight: bold; padding: 3px 6px; background-color: rgba(0, 120, 212, 0.15);")
            else:
                btn.setStyleSheet(f"border-bottom: 3px solid {k}; font-weight: bold; padding: 3px 6px;")

    def _choose_hl_custom_color(self):
        cur = self.single_viewer.current_highlight_color
        color = QColorDialog.getColor(cur, self, "형광펜 색상 선택")
        if color.isValid():
            self.single_viewer.set_highlight_color(color)
            self._highlight_selected_hl_color_btn(color)
            self.btn_hl_custom_color.setStyleSheet(f"border-bottom: 3px solid {color.name()}; font-weight: bold; padding: 3px 8px;")

    def _on_hl_opacity_combo_changed(self, idx: int):
        val = self.combo_hl_opacity.currentData()
        if val is not None:
            self.single_viewer.set_highlight_opacity(float(val))

    def _on_active_highlight_changed(self, has_active: bool, color: QColor, opacity: float):
        self._highlight_selected_hl_color_btn(color)
        for i in range(self.combo_hl_opacity.count()):
            val = self.combo_hl_opacity.itemData(i)
            if val is not None and abs(val - opacity) < 0.05:
                self.combo_hl_opacity.blockSignals(True)
                self.combo_hl_opacity.setCurrentIndex(i)
                self.combo_hl_opacity.blockSignals(False)
                break

    def _toggle_viewer_mouse_mode(self, target_mode: str):
        """동일 모드 재클릭 시 기본 'hand'(이동) 모드로 토글 전환"""
        current_mode = getattr(self.single_viewer, 'mouse_mode', 'hand')
        if current_mode == target_mode:
            self.set_viewer_mouse_mode("hand")
        else:
            self.set_viewer_mouse_mode(target_mode)

    def set_viewer_mouse_mode(self, mode: str):
        """마우스 모드 전환 ('hand': 화면 이동, 'select': 영역 선택, 'rect': 사각형, 'highlight': 형광펜) 및 UI 상태 동기화"""
        if mode not in ("hand", "select", "rect", "highlight"):
            mode = "hand"
        self.single_viewer.set_mouse_mode(mode)

        is_hand = (mode == "hand")
        is_select = (mode == "select")
        is_rect = (mode == "rect")
        is_highlight = (mode == "highlight")

        if hasattr(self, 'act_mode_hand'): self.act_mode_hand.setChecked(is_hand)
        if hasattr(self, 'act_mode_select'): self.act_mode_select.setChecked(is_select)
        if hasattr(self, 'act_mode_rect'): self.act_mode_rect.setChecked(is_rect)
        if hasattr(self, 'act_mode_highlight'): self.act_mode_highlight.setChecked(is_highlight)
        if hasattr(self, 'menu_act_hand'): self.menu_act_hand.setChecked(is_hand)
        if hasattr(self, 'menu_act_select'): self.menu_act_select.setChecked(is_select)
        if hasattr(self, 'menu_act_rect'): self.menu_act_rect.setChecked(is_rect)
        if hasattr(self, 'menu_act_highlight'): self.menu_act_highlight.setChecked(is_highlight)

        # 오직 해당 그리기 모드가 활성화되었을 때만 전용 속성 도구 바 노출 (디폴트는 숨김)
        if hasattr(self, 'toolbar_rect'):
            self.toolbar_rect.setVisible(is_rect)
        if hasattr(self, 'toolbar_highlight'):
            self.toolbar_highlight.setVisible(is_highlight)

        if hasattr(self, 'status') and self.status:
            if is_hand:
                self.status.showMessage("✋ 마우스 모드: 화면 이동 (좌클릭/우클릭 드래그로 스크롤 가능 | 선택 S | 사각형 R | 형광펜 T)", 3500)
            elif is_select:
                self.status.showMessage("⬚ 마우스 모드: 크롭 선택 (8개 핸들 조절 | 더블클릭 또는 Enter: 즉시 크롭)", 3500)
            elif is_rect:
                self.status.showMessage("🟥 마우스 모드: 직사각형 그리기 (다중 생성 가능 | Shift: 정사각형 | Enter: 적용)", 3500)
            elif is_highlight:
                self.status.showMessage("🖍️ 마우스 모드: 반투명 형광펜 (드래그로 칠하기 | 다중 생성 | 텍스트 선명 투과 | Enter: 적용)", 3500)

    def _on_mouse_mode_changed(self, mode: str):
        """단일 뷰어 내부 단축키(H/S/R/T)에 의한 모드 변경 시 메인 윈도우 UI 동기화"""
        is_hand = (mode == "hand")
        is_select = (mode == "select")
        is_rect = (mode == "rect")
        is_highlight = (mode == "highlight")

        if hasattr(self, 'act_mode_hand'): self.act_mode_hand.setChecked(is_hand)
        if hasattr(self, 'act_mode_select'): self.act_mode_select.setChecked(is_select)
        if hasattr(self, 'act_mode_rect'): self.act_mode_rect.setChecked(is_rect)
        if hasattr(self, 'act_mode_highlight'): self.act_mode_highlight.setChecked(is_highlight)
        if hasattr(self, 'menu_act_hand'): self.menu_act_hand.setChecked(is_hand)
        if hasattr(self, 'menu_act_select'): self.menu_act_select.setChecked(is_select)
        if hasattr(self, 'menu_act_rect'): self.menu_act_rect.setChecked(is_rect)
        if hasattr(self, 'menu_act_highlight'): self.menu_act_highlight.setChecked(is_highlight)
        if hasattr(self, 'toolbar_rect'):
            self.toolbar_rect.setVisible(is_rect)
        if hasattr(self, 'toolbar_highlight'):
            self.toolbar_highlight.setVisible(is_highlight)

    def _on_viewer_modified_changed(self, is_mod: bool):
        self._update_window_title()

    def _on_crop_applied(self):
        self._update_window_title()

    def _on_crop_apply_triggered(self):
        """상단 툴바 [✂️ 크롭 적용 (Enter)] 버튼 클릭 시 동작"""
        if self.stack.currentWidget() == self.single_viewer:
            if self.single_viewer.has_selection():
                self.single_viewer.apply_crop()
            else:
                self.set_viewer_mouse_mode("select")
                self.status.showMessage("✂️ 자를 영역을 마우스 드래그로 선택하세요. (완료 후 Enter 또는 [✂️ 크롭 적용] 클릭)", 4000)

    def _on_cutout_apply_triggered(self):
        """상단 툴바 [✂️ 구간 삭제 (Shift+Del)] 버튼 클릭 시 동작"""
        if self.stack.currentWidget() == self.single_viewer:
            if self.single_viewer.has_selection():
                self.single_viewer.apply_cutout('vertical')
            else:
                self.set_viewer_mouse_mode("select")
                self.status.showMessage("✂️ 삭제할 구간을 마우스 드래그로 선택하세요. (완료 후 [✂️ 구간 삭제] 또는 Shift+Delete)", 4000)

    def _update_window_title(self):
        if self.stack.currentWidget() == self.single_viewer and self.single_viewer.current_image_path:
            p = Path(self.single_viewer.current_image_path)
            mod_prefix = "* [수정됨] " if self.single_viewer.is_modified else ""
            self.setWindowTitle(f"{mod_prefix}{p.name} - K-See Studio")
        else:
            self.setWindowTitle("K-See Studio (알씨 완벽 대체 무광고 뷰어 & 인쇄)")

    def save_current_file(self) -> bool:
        """현재 수정된 이미지를 원본 파일에 덮어쓰기 저장 (미적용 도형 자동 각인)"""
        if getattr(self.single_viewer, 'rect_items', None):
            self.single_viewer.apply_rects()
        if getattr(self.single_viewer, 'highlight_items', None):
            self.single_viewer.apply_highlights()

        if self.single_viewer.is_modified:
            ok = self.single_viewer.save_current_image()
            if ok:
                self._update_window_title()
                p = self.single_viewer.current_image_path
                if p and p in getattr(self.grid_browser, 'cached_thumbs', {}):
                    del self.grid_browser.cached_thumbs[p]
            return ok
        return True

    def _check_unsaved_changes(self) -> bool:
        """수정 사항이 있을 경우 저장 여부 확인 다이얼로그 (True: 계속 진행, False: 작업 취소)"""
        if not getattr(self, "single_viewer", None):
            return True
        has_floating = bool(getattr(self.single_viewer, 'rect_items', None) or getattr(self.single_viewer, 'highlight_items', None))
        if not self.single_viewer.is_modified and not has_floating:
            return True

        filename = os.path.basename(self.single_viewer.current_image_path or "현재 이미지")
        msg_box = QMessageBox(self)
        msg_box.setWindowTitle("변경 사항 저장")
        msg_box.setText(f"'{filename}' 이미지의 변경 사항을 원본에 저장하시겠습니까?")
        btn_save = msg_box.addButton("저장(&S)", QMessageBox.ButtonRole.AcceptRole)
        btn_discard = msg_box.addButton("저장 안 함(&D)", QMessageBox.ButtonRole.DestructiveRole)
        btn_cancel = msg_box.addButton("취소", QMessageBox.ButtonRole.RejectRole)
        msg_box.setDefaultButton(btn_save)
        msg_box.exec()

        clicked = msg_box.clickedButton()
        if clicked == btn_save:
            return self.save_current_file()
        elif clicked == btn_discard:
            self.single_viewer.cancel_rects()
            self.single_viewer.cancel_highlights()
            self.single_viewer.is_modified = False
            self.single_viewer.undo_stack.clear()
            self.single_viewer.redo_stack.clear()
            self._update_window_title()
            return True
        else:
            return False

    def closeEvent(self, event):
        if not self._check_unsaved_changes():
            event.ignore()
            return
        try:
            KSeeSettings.save(self.settings)
        except Exception:
            pass
        event.accept()

    def _update_multi_instance_ui(self, checked: bool):
        title = "🗂️ 다중 창 ✓" if checked else "🗂️ 다중 창"
        tip = (
            "새 창으로 이미지 열기 (다중 창 허용) [현재: 켜짐 ✓]\n• 이미지를 열 때마다 새 창으로 엽니다.\n• 클릭하면 꺼짐(기존 창에서 교체하여 열기)으로 전환됩니다."
            if checked else
            "새 창으로 이미지 열기 (다중 창 허용) [현재: 꺼짐]\n• 기존 창에서 사진을 교체하여 엽니다 (알씨 기본값).\n• 클릭하면 켜짐(새 창으로 열기)으로 전환됩니다."
        )
        if hasattr(self, "btn_multi_instance"):
            self.btn_multi_instance.blockSignals(True)
            self.btn_multi_instance.setText(title)
            self.btn_multi_instance.setChecked(checked)
            self.btn_multi_instance.setToolTip(tip)
            self.btn_multi_instance.blockSignals(False)

        if hasattr(self, "menu_act_multi_instance"):
            self.menu_act_multi_instance.blockSignals(True)
            self.menu_act_multi_instance.setChecked(checked)
            self.menu_act_multi_instance.blockSignals(False)

    def _toggle_multi_instance(self, checked: bool):
        self.settings["allow_multi_instance"] = checked
        self._update_multi_instance_ui(checked)
        try:
            KSeeSettings.save(self.settings)
        except Exception:
            pass
        msg = "새 창 열기 모드 활성화됨 (다중 창 ✓)" if checked else "단일 창 교체 열기 모드 (알씨 기본값)"
        self.statusBar().showMessage(f"설정 저장됨: {msg}", 3000)

    def bring_to_front(self):
        """기존 창을 화면 맨 앞으로 가져오고 무조건 전체 창(최대화) 상태로 활성화"""
        try:
            self.showMaximized()
            self.raise_()
            self.activateWindow()

            if sys.platform == "win32":
                hwnd = int(self.winId())
                SW_SHOWMAXIMIZED = 3
                ctypes.windll.user32.ShowWindow(hwnd, SW_SHOWMAXIMIZED)
                ctypes.windll.user32.SetForegroundWindow(hwnd)
        except Exception:
            pass

    def _build_statusbar(self):
        self.status = QStatusBar()
        self.setStatusBar(self.status)
        self.status_file_info = QLabel("준비됨 (이미지를 열거나 폴더를 드래그 앤 드롭하세요)")
        self.status.addWidget(self.status_file_info, 1)

        self.status_index_info = QLabel("")
        self.status.addPermanentWidget(self.status_index_info)

    def _apply_theme(self, theme: str):
        self.settings["theme"] = theme
        KSeeSettings.save(self.settings)

        is_dark = (theme == "dark")
        if theme == "system":
            # 윈도우 레지스트리에서 다크모드 감지
            try:
                import winreg
                key = winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
                )
                val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
                is_dark = (val == 0)
            except Exception:
                is_dark = False

        if is_dark:
            qss = """
            QMainWindow, QDialog, QWidget { background-color: #202020; color: #f0f0f0; }
            QMenuBar { background-color: #2b2b2b; color: #f0f0f0; border-bottom: 1px solid #3d3d3d; }
            QMenuBar::item:selected { background-color: #3e3e3e; }
            QMenu { background-color: #2b2b2b; color: #f0f0f0; border: 1px solid #444; }
            QMenu::item:selected { background-color: #0078d4; color: white; }
            QToolBar { background-color: #282828; border-bottom: 1px solid #383838; spacing: 3px; padding: 1px 3px; }
            QToolButton { background: transparent; padding: 4px 7px; border-radius: 4px; color: #f0f0f0; }
            QToolButton:hover { background-color: #3e3e3e; }
            QToolButton:pressed { background-color: #505050; }
            /* 우측 오버플로우 확장 버튼(숨겨진 메뉴 알림) 별색 하이라이트 */
            QToolBarExtension, QToolButton#qt_toolbar_ext_button {
                background-color: #0078D4;
                color: #FFFFFF;
                border: 1px solid #2B88D8;
                border-radius: 4px;
                padding: 3px 6px;
                margin: 1px 3px;
                font-weight: bold;
            }
            QToolBarExtension:hover, QToolButton#qt_toolbar_ext_button:hover {
                background-color: #1084D9;
                border: 1px solid #4AA3DF;
            }
            QListWidget { background-color: #1a1a1a; color: #f0f0f0; border: none; outline: none; }
            QListWidget::item { border-radius: 6px; padding: 4px; color: #f0f0f0; }
            QListWidget::item:hover:!selected { background-color: #333333; color: #f0f0f0; }
            QListWidget::item:selected { background-color: #0078d4; color: #ffffff; }
            QListWidget::item:selected:hover { background-color: #1084d9; color: #ffffff; }
            QListWidget::item:selected:!active { background-color: #0078d4; color: #ffffff; }
            QTreeWidget, QTreeView { background-color: #1a1a1a; color: #f0f0f0; border: none; outline: none; }
            QTreeWidget::item, QTreeView::item { border-radius: 4px; padding: 3px; color: #f0f0f0; }
            QTreeWidget::item:hover:!selected, QTreeView::item:hover:!selected { background-color: #333333; color: #f0f0f0; }
            QTreeWidget::item:selected, QTreeView::item:selected { background-color: #0078d4; color: #ffffff; }
            QTreeWidget::item:selected:hover, QTreeView::item:selected:hover { background-color: #1084d9; color: #ffffff; }
            QTreeWidget::item:selected:!active, QTreeView::item:selected:!active { background-color: #0078d4; color: #ffffff; }
            QHeaderView::section { background-color: #2b2b2b; color: #f0f0f0; border: 1px solid #3d3d3d; padding: 4px; font-weight: bold; }
            QGroupBox { font-weight: bold; border: 1px solid #444; border-radius: 6px; margin-top: 10px; padding-top: 10px; }
            QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
            QPushButton { background-color: #3a3a3a; border: 1px solid #555; border-radius: 4px; padding: 6px 12px; color: #f0f0f0; }
            QPushButton:hover { background-color: #4a4a4a; }
            QPushButton:pressed { background-color: #2a2a2a; }
            QComboBox, QSpinBox { background-color: #2a2a2a; border: 1px solid #555; border-radius: 4px; padding: 4px; color: #f0f0f0; }
            QStatusBar { background-color: #2b2b2b; color: #bbb; border-top: 1px solid #3d3d3d; }
            SingleImageViewer, SingleImageViewer > QWidget { background-color: #262626; }
            """
        else:
            qss = """
            QMainWindow, QDialog, QWidget { background-color: #f8f9fa; color: #212529; }
            QMenuBar { background-color: #f1f3f5; color: #212529; border-bottom: 1px solid #dee2e6; }
            QMenuBar::item:selected { background-color: #e9ecef; }
            QMenu { background-color: #ffffff; color: #212529; border: 1px solid #ced4da; }
            QMenu::item:selected { background-color: #0078d4; color: white; }
            QToolBar { background-color: #f1f3f5; border-bottom: 1px solid #dee2e6; spacing: 3px; padding: 1px 3px; }
            QToolButton { background: transparent; padding: 4px 7px; border-radius: 4px; color: #212529; }
            QToolButton:hover { background-color: #e9ecef; }
            QToolButton:pressed { background-color: #dee2e6; }
            /* 우측 오버플로우 확장 버튼(숨겨진 메뉴 알림) 별색 하이라이트 */
            QToolBarExtension, QToolButton#qt_toolbar_ext_button {
                background-color: #0078D4;
                color: #FFFFFF;
                border: 1px solid #005A9E;
                border-radius: 4px;
                padding: 3px 6px;
                margin: 1px 3px;
                font-weight: bold;
            }
            QToolBarExtension:hover, QToolButton#qt_toolbar_ext_button:hover {
                background-color: #1084D9;
            }
            QListWidget { background-color: #ffffff; color: #212529; border: none; outline: none; }
            QListWidget::item { border-radius: 6px; padding: 4px; color: #212529; }
            QListWidget::item:hover:!selected { background-color: #e9ecef; color: #212529; }
            QListWidget::item:selected { background-color: #0078d4; color: #ffffff; }
            QListWidget::item:selected:hover { background-color: #1084d9; color: #ffffff; }
            QListWidget::item:selected:!active { background-color: #0078d4; color: #ffffff; }
            QTreeWidget, QTreeView { background-color: #ffffff; color: #212529; border: none; outline: none; }
            QTreeWidget::item, QTreeView::item { border-radius: 4px; padding: 3px; color: #212529; }
            QTreeWidget::item:hover:!selected, QTreeView::item:hover:!selected { background-color: #e9ecef; color: #212529; }
            QTreeWidget::item:selected, QTreeView::item:selected { background-color: #0078d4; color: #ffffff; }
            QTreeWidget::item:selected:hover, QTreeView::item:selected:hover { background-color: #1084d9; color: #ffffff; }
            QTreeWidget::item:selected:!active, QTreeView::item:selected:!active { background-color: #0078d4; color: #ffffff; }
            QHeaderView::section { background-color: #f1f3f5; color: #212529; border: 1px solid #dee2e6; padding: 4px; font-weight: bold; }
            QGroupBox { font-weight: bold; border: 1px solid #ced4da; border-radius: 6px; margin-top: 10px; padding-top: 10px; }
            QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
            QPushButton { background-color: #e9ecef; border: 1px solid #ced4da; border-radius: 4px; padding: 6px 12px; color: #212529; }
            QPushButton:hover { background-color: #dee2e6; }
            QPushButton:pressed { background-color: #ced4da; }
            QComboBox, QSpinBox { background-color: #ffffff; border: 1px solid #ced4da; border-radius: 4px; padding: 4px; color: #212529; }
            QStatusBar { background-color: #f1f3f5; color: #495057; border-top: 1px solid #dee2e6; }
            SingleImageViewer, SingleImageViewer > QWidget { background-color: #262626; }
            """
        self.setStyleSheet(qss)

        # 툴바 오버플로우 버튼 툴팁 안내 지정
        for tb_name in ("toolbar_main", "toolbar_tools"):
            tb = getattr(self, tb_name, None)
            if tb:
                ext = tb.findChild(QWidget, "qt_toolbar_ext_button")
                if ext:
                    ext.setToolTip("숨겨진 도구 더보기 (클릭)")

        # 단일 뷰어 캔버스 배경은 라이트/다크 테마와 무관하게 최적의 딥 차콜 (#262626) 유지
        if hasattr(self, 'single_viewer'):
            self.single_viewer.setBackgroundBrush(QBrush(QColor("#262626")))
            self.single_viewer.setStyleSheet("background-color: #262626; border: none;")

    def _toggle_theme_quick(self):
        curr = self.settings.get("theme", "system")
        nxt = "light" if curr == "dark" else "dark"
        self._apply_theme(nxt)

    # ------------------------------------------------------------------
    # 파일 탐색 및 열기 로직
    # ------------------------------------------------------------------
    def open_file_dialog(self):
        last_dir = self.current_folder or self.settings.get("last_folder") or os.path.expanduser("~")
        file_path, _ = QFileDialog.getOpenFileName(
            self, "이미지 파일 열기", last_dir,
            "이미지 파일 (*.jpg *.jpeg *.png *.bmp *.webp *.heic *.gif *.tiff *.eps);;모든 파일 (*.*)"
        )
        if file_path:
            self.open_path(file_path)

    def open_path(self, path_str: str):
        path = Path(path_str)
        if path.is_dir():
            self.load_folder(str(path), lazy=False)
            self.switch_to_grid()
        elif path.is_file():
            self.load_folder(str(path.parent), select_file=str(path), lazy=True)
            self.switch_to_single(str(path))

    def load_folder(self, folder_path: str, select_file: Optional[str] = None, lazy: bool = False):
        self.current_folder = folder_path
        self.settings["last_folder"] = folder_path

        # 폴더 내 모든 지원 이미지 파일 스캔 (자연 순서 정렬 적용)
        files = []
        try:
            entries = [
                p for p in Path(folder_path).iterdir()
                if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
            ]
            entries.sort(key=lambda x: natural_sort_key(x.name))
            files = [str(p) for p in entries]
        except Exception:
            pass

        self.image_files = files
        self.grid_browser.set_folder(folder_path, files, select_file, lazy=lazy)

        if select_file and select_file in files:
            self.current_index = files.index(select_file)
        elif files:
            self.current_index = 0
        else:
            self.current_index = -1

    def handle_dropped_files(self, paths: List[str]):
        if not paths:
            return

        # 1. 드롭된 경로 중 폴더와 지원 이미지 분리
        valid_folders = []
        valid_images = []

        for p_str in paths:
            if not p_str or not os.path.exists(p_str):
                continue
            p = Path(p_str)
            if p.is_dir():
                valid_folders.append(str(p))
            elif p.is_file():
                if p.suffix.lower() in SUPPORTED_EXTENSIONS:
                    valid_images.append(str(p))

        # 폴더를 떨군 경우: 해당 폴더를 그리드 모드로 열기
        if valid_folders:
            self.load_folder(valid_folders[0])
            self.switch_to_grid()
            return

        # 이미지 파일들을 떨군 경우:
        if valid_images:
            first_img = valid_images[0]
            parent_dir = str(Path(first_img).parent)
            self.load_folder(parent_dir, select_file=first_img)

            if self.stack.currentWidget() == self.grid_browser:
                # 그리드 뷰 상태에서 떨군 경우: 드롭된 파일들을 그리드에서 다중 선택
                self.grid_browser.select_paths(valid_images)
            else:
                # 단일 뷰 상태에서 떨군 경우: 첫 번째 이미지를 즉시 단일 뷰로 표시
                self.switch_to_single(first_img)
            return

        # 만약 지원 이미지 포맷이 아닌 일반 파일만 떨군 경우 (예: .bat, .txt 등):
        # 해당 파일이 위치한 폴더로 이동하여 이미지들을 탐색
        for p_str in paths:
            if p_str and os.path.exists(p_str):
                p = Path(p_str)
                parent_dir = str(p.parent)
                self.load_folder(parent_dir)
                if self.image_files:
                    if self.stack.currentWidget() == self.grid_browser:
                        self.grid_browser.select_path(self.image_files[0])
                    else:
                        self.switch_to_single(self.image_files[0])
                break

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self.handle_dropped_files(paths)
            event.acceptProposedAction()

    # ------------------------------------------------------------------
    # 모드 전환 로직 (알씨 핵심 UX)
    # ------------------------------------------------------------------
    def toggle_view_mode(self):
        if self.stack.currentIndex() == 0:
            self.switch_to_grid()
        else:
            if self.current_index >= 0 and self.current_index < len(self.image_files):
                self.switch_to_single(self.image_files[self.current_index])
            else:
                self.switch_to_single()

    def switch_to_grid(self):
        """단일 뷰 -> 썸네일 그리드 모드 전환 (알씨 스타일)"""
        if not self._check_unsaved_changes():
            return
        self.single_viewer.clear_selection()
        if hasattr(self, 'toolbar_rect'):
            self.toolbar_rect.hide()
        if hasattr(self, 'toolbar_highlight'):
            self.toolbar_highlight.hide()
        self.grid_browser.ensure_loaded()
        if self.current_index >= 0 and self.current_index < len(self.image_files):
            self.grid_browser.select_path(self.image_files[self.current_index])
        self.stack.setCurrentIndex(1)
        self.btn_mode_toggle.setText("🖼️ 단일 뷰 (Enter)")
        self.status_index_info.setText(f"그리드 모드 (총 {len(self.image_files)}개)")

    def on_single_viewer_selection_changed(self, rect: QRectF):
        """단일 뷰어에서 마우스 영역 선택 변경 시 상태 표시줄 실시간 안내"""
        if not rect.isEmpty() and rect.isValid():
            w = int(round(rect.width()))
            h = int(round(rect.height()))
            sw, sh = self.single_viewer.get_selection_screen_size()
            zoom_pct = int(round(self.single_viewer.zoom_factor * 100))
            self.status_file_info.setText(
                f"✂️ 선택 영역: 원본 {w} × {h} px  |  화면 {sw} × {sh} px ({zoom_pct}%)  |  Enter/더블클릭/[크롭 적용]: 즉시 자르기  |  우클릭: 추가 메뉴"
            )
        else:
            if self.current_index >= 0 and self.current_index < len(self.image_files):
                target_path = self.image_files[self.current_index]
                if os.path.exists(target_path):
                    p = Path(target_path)
                    size_mb = p.stat().st_size / (1024 * 1024)
                    pix = self.single_viewer.current_pixmap
                    dims = f"{pix.width()} × {pix.height()}" if pix else ""
                    zoom_pct = int(round(self.single_viewer.zoom_factor * 100))
                    self.status_file_info.setText(f"{p.name}  |  {dims} ({zoom_pct}%)  |  {size_mb:.2f} MB")

    def _on_single_viewer_zoom_changed(self, zoom_factor: float):
        """단일 뷰어 배율 변경 시 상태 표시줄 배율 실시간 동기화"""
        if self.stack.currentWidget() == self.single_viewer and not self.single_viewer.has_selection():
            if self.current_index >= 0 and self.current_index < len(self.image_files):
                target_path = self.image_files[self.current_index]
                if os.path.exists(target_path):
                    p = Path(target_path)
                    size_mb = p.stat().st_size / (1024 * 1024)
                    pix = self.single_viewer.current_pixmap
                    dims = f"{pix.width()} × {pix.height()}" if pix else ""
                    zoom_pct = int(round(zoom_factor * 100))
                    self.status_file_info.setText(f"{p.name}  |  {dims} ({zoom_pct}%)  |  {size_mb:.2f} MB")

    def changeEvent(self, event):
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            self._check_current_file_renamed()
        super().changeEvent(event)

    def _watch_image_file(self, file_path: str):
        """파일 및 부모 폴더를 QFileSystemWatcher에 등록"""
        if not file_path or not os.path.exists(file_path):
            return
        abs_file = os.path.abspath(file_path)
        parent_dir = os.path.dirname(abs_file)
        try:
            if hasattr(self, "fs_watcher"):
                dirs = self.fs_watcher.directories()
                if parent_dir and os.path.isdir(parent_dir) and parent_dir not in dirs:
                    self.fs_watcher.addPath(parent_dir)
                files = self.fs_watcher.files()
                if abs_file not in files:
                    self.fs_watcher.addPath(abs_file)
        except Exception:
            pass

    def _on_fs_directory_changed(self, path: str):
        if hasattr(self, "_rename_timer"):
            self._rename_timer.start(250)

    def _on_fs_file_changed(self, path: str):
        if hasattr(self, "_rename_timer"):
            self._rename_timer.start(250)

    def _check_current_file_renamed(self):
        """외부(탐색기 등)에서 현재 열린 파일명이 바뀌었는지 NTFS st_ino로 1:1 자동 감지"""
        cur_path = self.single_viewer.current_image_path
        if not cur_path or self.current_image_ino is None:
            return

        # 만약 원래 파일이 여전히 존재하고 inode가 일치하면 변경 없음
        if os.path.exists(cur_path):
            try:
                if os.stat(cur_path).st_ino == self.current_image_ino:
                    return
            except Exception:
                pass

        # 파일이 사라졌거나 inode가 다름 -> 부모 폴더에서 동일한 st_ino를 가진 이미지 파일 탐색
        parent_dir = os.path.dirname(os.path.abspath(cur_path))
        if not os.path.isdir(parent_dir):
            return

        found_new_path = None
        try:
            for entry in os.scandir(parent_dir):
                if entry.is_file() and Path(entry.name).suffix.lower() in SUPPORTED_EXTENSIONS:
                    try:
                        if os.stat(entry.path).st_ino == self.current_image_ino:
                            found_new_path = entry.path
                            break
                    except Exception:
                        pass
        except Exception:
            pass

        if found_new_path and os.path.abspath(found_new_path) != os.path.abspath(cur_path):
            self._apply_image_renamed(cur_path, found_new_path)

    def _apply_image_renamed(self, old_path: str, new_path: str):
        """바뀐 파일명을 단일 뷰어, 폴더 목록, 창 제목, 상태표시줄에 실시간 동기화"""
        # 감시자에서 이전 파일 경로 제거
        try:
            if hasattr(self, "fs_watcher"):
                old_abs = os.path.abspath(old_path)
                if old_abs in self.fs_watcher.files():
                    self.fs_watcher.removePath(old_abs)
        except Exception:
            pass

        # 썸네일 캐시 마이그레이션 (재디코딩 지연 방지)
        try:
            if hasattr(self, "grid_browser") and hasattr(self.grid_browser, "cached_thumbs"):
                if old_path in self.grid_browser.cached_thumbs:
                    self.grid_browser.cached_thumbs[new_path] = self.grid_browser.cached_thumbs.pop(old_path)
        except Exception:
            pass

        self.single_viewer.current_image_path = new_path
        try:
            self.current_image_ino = os.stat(new_path).st_ino
        except Exception:
            pass

        self._watch_image_file(new_path)

        # 폴더 파일 목록 재스캔 및 인덱스 동기화
        folder = os.path.dirname(os.path.abspath(new_path))
        self.load_folder(folder, select_file=new_path)

        p = Path(new_path)
        self.setWindowTitle(f"{p.name} - K-See Studio")
        size_mb = p.stat().st_size / (1024 * 1024)
        pix = self.single_viewer.current_pixmap
        dims = f"{pix.width()} × {pix.height()}" if pix else ""
        zoom_pct = int(round(self.single_viewer.zoom_factor * 100))
        self.status_file_info.setText(f"{p.name}  |  {dims} ({zoom_pct}%)  |  {size_mb:.2f} MB")
        self.status_index_info.setText(f"{self.current_index + 1} / {len(self.image_files)}")
        self.status.showMessage(
            f"📢 파일명 변경 감지: '{Path(old_path).name}' ➔ '{p.name}' (자동 동기화 완료)", 6000
        )

    def switch_to_single(self, path: Optional[str] = None):
        """썸네일 그리드 -> 단일 뷰 모드 전환 (알씨 스타일)"""
        target_path = path
        if not target_path and self.current_index >= 0 and self.current_index < len(self.image_files):
            target_path = self.image_files[self.current_index]

        if target_path and os.path.exists(target_path):
            ok = self.single_viewer.load_image(target_path)
            if ok:
                try:
                    self.current_image_ino = os.stat(target_path).st_ino
                except Exception:
                    self.current_image_ino = None
                self._watch_image_file(target_path)

                if target_path in self.image_files:
                    self.current_index = self.image_files.index(target_path)
                p = Path(target_path)
                size_mb = p.stat().st_size / (1024 * 1024)
                pix = self.single_viewer.current_pixmap
                dims = f"{pix.width()} × {pix.height()}" if pix else ""
                zoom_pct = int(round(self.single_viewer.zoom_factor * 100))
                self.status_file_info.setText(f"{p.name}  |  {dims} ({zoom_pct}%)  |  {size_mb:.2f} MB")
                self.status_index_info.setText(f"{self.current_index + 1} / {len(self.image_files)}")
                self.setWindowTitle(f"{p.name} - K-See Studio")

        self.stack.setCurrentIndex(0)
        self.btn_mode_toggle.setText("▦ 그리드 모드 (Enter)")
        cur_mode = getattr(self.single_viewer, 'mouse_mode', 'hand')
        if hasattr(self, 'toolbar_rect'):
            self.toolbar_rect.setVisible(cur_mode == "rect")
        if hasattr(self, 'toolbar_highlight'):
            self.toolbar_highlight.setVisible(cur_mode == "highlight")

    def open_image_from_grid(self, path: str):
        self.switch_to_single(path)

    def _on_grid_selection_changed(self, selected_paths: List[str]):
        if selected_paths:
            p = selected_paths[-1]
            if p in self.image_files:
                self.current_index = self.image_files.index(p)
            self.status_file_info.setText(f"{len(selected_paths)}개 선택됨")

    def show_prev_image(self):
        self._check_current_file_renamed()
        if not self.image_files:
            return
        if not self._check_unsaved_changes():
            return
        if self.current_index > 0:
            self.current_index -= 1
        else:
            self.current_index = len(self.image_files) - 1
        self.switch_to_single(self.image_files[self.current_index])

    def show_next_image(self):
        self._check_current_file_renamed()
        if not self.image_files:
            return
        if not self._check_unsaved_changes():
            return
        if self.current_index < len(self.image_files) - 1:
            self.current_index += 1
        else:
            self.current_index = 0
        self.switch_to_single(self.image_files[self.current_index])

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.showMaximized()
        else:
            self.showFullScreen()

    def set_grid_view_mode(self, mode: int):
        """그리드 뷰 모드 즉시 전환 (Ctrl+Shift+1~6 탐색기 스타일 단축키)"""
        if self.stack.currentWidget() != self.grid_browser:
            self.switch_to_grid()
        self.grid_browser.set_view_mode(mode)

    def keyPressEvent(self, event):
        key = event.key()
        modifiers = event.modifiers()

        # Ctrl + Shift + 1~6 탐색기 스타일 뷰 모드 전환
        if (modifiers & Qt.KeyboardModifier.ControlModifier) and (modifiers & Qt.KeyboardModifier.ShiftModifier):
            mode_map = {
                Qt.Key.Key_1: 1, Qt.Key.Key_Exclam: 1,
                Qt.Key.Key_2: 2, Qt.Key.Key_At: 2,
                Qt.Key.Key_3: 3, Qt.Key.Key_NumberSign: 3,
                Qt.Key.Key_4: 4, Qt.Key.Key_Dollar: 4,
                Qt.Key.Key_5: 5, Qt.Key.Key_Percent: 5,
                Qt.Key.Key_6: 6, Qt.Key.Key_AsciiCircum: 6,
            }
            if key in mode_map:
                self.set_grid_view_mode(mode_map[key])
                event.accept()
                return

        if key == Qt.Key.Key_Escape:
            if self.isFullScreen():
                self.showMaximized()
                event.accept()
                return
            self.close()
            event.accept()
            return
        elif key == Qt.Key.Key_F2:
            self.rename_current_file()
            event.accept()
            return
        elif key == Qt.Key.Key_F11:
            self.toggle_fullscreen()
            event.accept()
            return
        super().keyPressEvent(event)

    def rename_current_file(self):
        """현재 열린(또는 그리드에서 선택된) 이미지 파일명 변경 (F2 단축키, nomacs 스타일 팝업)"""
        # 현재 모드에 따라 대상 파일 결정
        if self.stack.currentWidget() == self.single_viewer:
            target_path = self.single_viewer.current_image_path
        else:
            selected = self.grid_browser.get_selected_paths()
            if selected:
                target_path = selected[0]
            elif 0 <= self.current_index < len(self.image_files):
                target_path = self.image_files[self.current_index]
            else:
                target_path = None

        if not target_path or not os.path.exists(target_path):
            self.status.showMessage("⚠️ 이름을 변경할 이미지가 없습니다.", 3000)
            return

        dlg = KSeeRenameDialog(target_path, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            new_name = dlg.get_new_name()
            old_path = os.path.abspath(target_path)
            parent_dir = os.path.dirname(old_path)
            new_path = os.path.join(parent_dir, new_name)

            if old_path == os.path.abspath(new_path):
                return

            try:
                # 윈도우 파일시스템은 대소문자를 구분하지 않으므로, 대소문자만 변경 시 임시 파일명 경유
                if old_path.lower() == os.path.abspath(new_path).lower():
                    temp_path = new_path + f".ksee_rename_tmp_{int(time.time()*1000)}"
                    os.rename(old_path, temp_path)
                    os.rename(temp_path, new_path)
                else:
                    os.rename(old_path, new_path)
            except Exception as e:
                QMessageBox.critical(self, "이름 바꾸기 실패", f"파일명을 변경하는 중 오류가 발생했습니다:\n{str(e)}")
                return

            # 이름 변경 내역 뷰어 및 내부 상태 동기화
            self._apply_image_renamed(old_path, new_path)

    def delete_current_file(self):
        targets = self._get_target_files()
        if not targets:
            return
        msg = f"선택한 {len(targets)}개 파일을 휴지통으로 삭제하시겠습니까?" if len(targets) > 1 else f"'{Path(targets[0]).name}' 파일을 삭제하시겠습니까?"
        ret = QMessageBox.question(self, "파일 삭제", msg, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if ret == QMessageBox.StandardButton.Yes:
            for p in targets:
                try:
                    os.remove(p)
                except Exception as e:
                    QMessageBox.warning(self, "삭제 실패", f"{p} 삭제 오류:\n{e}")
            if self.current_folder:
                self.load_folder(self.current_folder)
                if self.stack.currentIndex() == 0:
                    self.switch_to_single()

    # ------------------------------------------------------------------
    # ImageMagick 도구 통합 실행 로직
    # ------------------------------------------------------------------
    def _get_target_files(self) -> List[str]:
        """현재 모드(단일 뷰 vs 그리드 다중 선택)에 맞춰 대상 파일 목록 반환"""
        if self.stack.currentIndex() == 1:
            selected = self.grid_browser.get_selected_paths()
            if selected:
                return selected
        if self.current_index >= 0 and self.current_index < len(self.image_files):
            return [self.image_files[self.current_index]]
        return []

    def run_rotate(self, angle: int):
        targets = self._get_target_files()
        if not targets:
            QMessageBox.information(self, "알림", "회전할 이미지를 먼저 선택하세요.")
            return
        succ, fail = ImageMagickRunner.rotate(targets, angle)
        self._refresh_current_view()
        self.status.showMessage(f"회전 완료: 성공 {succ}개 / 실패 {fail}개", 4000)

    def run_compress_extent(self):
        targets = self._get_target_files()
        if not targets:
            QMessageBox.information(self, "알림", "압축할 이미지를 선택하세요.")
            return
        kb, ok = QInputDialog.getInt(self, "맞춤 압축", "목표 최대 용량 (KB):", self.settings.get("target_kb", 997), 10, 50000)
        if not ok:
            return
        self.settings["target_kb"] = kb
        KSeeSettings.save(self.settings)

        succ, fail, out_dir = ImageMagickRunner.compress_size(targets, max_kb=kb)
        QMessageBox.information(
            self, "압축 완료",
            f"용량 압축 완료!\n성공: {succ}개 / 실패: {fail}개\n\n저장 폴더:\n{out_dir}"
        )
        if self.current_folder:
            self.load_folder(self.current_folder)

    def run_resize_width(self):
        targets = self._get_target_files()
        if not targets:
            QMessageBox.information(self, "알림", "리사이즈할 이미지를 선택하세요.")
            return
        width, ok = QInputDialog.getInt(
            self, "가로 크기 리사이즈",
            "조정할 가로 픽셀(px) 입력 (세로 비율 자동 유지):",
            self.settings.get("target_width", 1024), 32, 16000
        )
        if not ok:
            return
        self.settings["target_width"] = width
        KSeeSettings.save(self.settings)

        succ, fail = ImageMagickRunner.resize_width(targets, target_width=width)
        QMessageBox.information(
            self, "리사이즈 완료",
            f"리사이즈 완료!\n성공: {succ}개 / 실패: {fail}개\n(결과 파일명: *_resized.jpg)"
        )
        if self.current_folder:
            self.load_folder(self.current_folder)

    def run_add_border(self):
        targets = self._get_target_files()
        if not targets:
            QMessageBox.information(self, "알림", "테두리를 넣을 이미지를 선택하세요.")
            return
        succ, fail, out_dir = ImageMagickRunner.add_border(
            targets,
            border_size=self.settings.get("border_size", 1),
            border_color=self.settings.get("border_color", "#D3D3D3")
        )
        QMessageBox.information(
            self, "테두리 완료",
            f"테두리 적용 완료!\n성공: {succ}개 / 실패: {fail}개\n\n저장 폴더:\n{out_dir}"
        )
        if self.current_folder:
            self.load_folder(self.current_folder)

    def run_convert_jpg(self):
        targets = self._get_target_files()
        if not targets:
            QMessageBox.information(self, "알림", "변환할 이미지를 선택하세요.")
            return
        succ, fail = ImageMagickRunner.convert_to_jpg(targets)
        msg = f"JPG 일괄 변환 완료!\n성공: {succ}개 / 실패: {fail}개"
        if fail > 0 and not ImageMagickRunner.get_magick_path():
            msg += "\n\n💡 참고: HEIC 포맷 변환은 ImageMagick 설치가 필요합니다:\nCMD에서 'winget install ImageMagick.ImageMagick' 실행"
        QMessageBox.information(self, "변환 결과", msg)
        if self.current_folder:
            self.load_folder(self.current_folder)

    def run_jpeg_to_jpg(self):
        """선택된 (또는 현재 폴더 내) .jpeg 확장자를 .jpg로 즉시 변경 (초고속 무손실 파일명 변경)"""
        if not self.current_folder or not os.path.exists(self.current_folder):
            QMessageBox.information(self, "알림", "열려 있는 폴더가 없습니다.")
            return

        # 1. 대상 파일 결정
        is_single = (self.stack.currentWidget() == self.single_viewer)
        if is_single:
            cur_img = self.single_viewer.current_image_path
            targets = [cur_img] if (cur_img and Path(cur_img).suffix.lower() == ".jpeg") else []
        else:
            selected = self.grid_browser.get_selected_paths()
            targets = [p for p in selected if Path(p).suffix.lower() == ".jpeg"]

        # 현재 폴더 내 전체 .jpeg 파일 목록
        folder_jpegs = [p for p in self.image_files if Path(p).suffix.lower() == ".jpeg"]

        # 만약 선택된 타겟이 없는 경우: 폴더 내 .jpeg 일괄 변경 제안
        if not targets:
            if not folder_jpegs:
                QMessageBox.information(self, "알림", "현재 폴더에 변경할 .jpeg 파일이 없습니다.")
                return

            ret = QMessageBox.question(
                self,
                "확장자 일괄 변경 (jpeg ➔ jpg)",
                f"현재 폴더에서 {len(folder_jpegs)}개의 .jpeg 파일이 발견되었습니다.\n모두 .jpg 확장자로 변경하시겠습니까?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
            )
            if ret != QMessageBox.StandardButton.Yes:
                return
            targets = folder_jpegs
        else:
            # 타겟이 2개 이상 선택된 경우 확인 대화상자
            if len(targets) > 1:
                ret = QMessageBox.question(
                    self,
                    "확장자 일괄 변경 (jpeg ➔ jpg)",
                    f"선택한 {len(targets)}개의 .jpeg 파일을 .jpg 확장자로 변경하시겠습니까?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                )
                if ret != QMessageBox.StandardButton.Yes:
                    return

        # 2. 초고속 무손실 파일명 변경
        succ = 0
        skip = 0
        current_opened = self.single_viewer.current_image_path
        current_renamed_new = None

        for old_p in targets:
            p = Path(old_p)
            new_p = p.with_suffix(".jpg")

            if new_p.exists():
                skip += 1
                continue

            try:
                # 그리드 썸네일 캐시 마이그레이션
                if hasattr(self, "grid_browser") and hasattr(self.grid_browser, "cached_thumbs"):
                    if str(old_p) in self.grid_browser.cached_thumbs:
                        self.grid_browser.cached_thumbs[str(new_p)] = self.grid_browser.cached_thumbs.pop(str(old_p))

                os.rename(str(old_p), str(new_p))
                succ += 1

                if current_opened and os.path.abspath(old_p) == os.path.abspath(current_opened):
                    current_renamed_new = str(new_p)

            except Exception:
                skip += 1

        # 3. 뷰어 및 폴더 목록 실시간 동기화
        if succ > 0:
            if is_single and current_renamed_new:
                self._apply_image_renamed(current_opened, current_renamed_new)
            else:
                first_target = str(Path(targets[0]).with_suffix(".jpg"))
                self.load_folder(self.current_folder, select_file=first_target)

            msg = f"{succ}개의 .jpeg 파일이 .jpg로 변경되었습니다!"
            if skip > 0:
                msg += f"\n(동일한 이름이 이미 존재하여 건너뜀: {skip}개)"
            QMessageBox.information(self, "확장자 변경 완료", msg)
            self.status.showMessage(f"📢 jpeg ➔ jpg 변경 완료: {succ}개 완료", 5000)
        else:
            QMessageBox.warning(self, "알림", f"변경 가능한 파일이 없거나 이미 같은 이름의 .jpg 파일이 존재합니다. (건너뜀: {skip}개)")

    def run_eps_to_pdf(self):
        targets = [p for p in self._get_target_files() if Path(p).suffix.lower() == ".eps"]
        if not targets:
            QMessageBox.information(self, "알림", "선택 항목 중 EPS 파일이 없습니다.")
            return
        succ, fail = ImageMagickRunner.eps_to_pdf(targets)
        msg = f"EPS → PDF 변환 완료!\n성공: {succ}개 / 실패: {fail}개"
        if fail > 0 and not (ImageMagickRunner.get_gs_path() or ImageMagickRunner.get_magick_path()):
            msg += "\n\n💡 참고: EPS 변환은 Ghostscript 또는 ImageMagick이 필요합니다:\nCMD에서 'winget install ImageMagick.ImageMagick' 실행"
        QMessageBox.information(self, "변환 결과", msg)

    def _refresh_current_view(self):
        if self.current_folder:
            curr_path = self.image_files[self.current_index] if (self.current_index >= 0 and self.current_index < len(self.image_files)) else None
            self.load_folder(self.current_folder, select_file=curr_path)
            if self.stack.currentIndex() == 0 and curr_path:
                self.switch_to_single(curr_path)

    # ------------------------------------------------------------------
    # 인쇄 다이얼로그 호출
    # ------------------------------------------------------------------
    def open_print_dialog(self):
        targets = self._get_target_files()
        if not targets:
            if self.image_files:
                targets = self.image_files
            else:
                QMessageBox.information(self, "알림", "인쇄할 이미지가 없습니다.")
                return

        dlg = KSeePrintDialog(targets, current_index=self.current_index, parent=self)
        dlg.exec()

    # ------------------------------------------------------------------
    # 마우스 우클릭 컨텍스트 메뉴 (원클릭 도구 팝업)
    # ------------------------------------------------------------------
    def contextMenuEvent(self, event):
        targets = self._get_target_files()
        if not targets:
            return

        menu = QMenu(self)

        # 단일 뷰어 모드이고 사각형들이 그려진 경우
        if self.stack.currentWidget() == self.single_viewer and getattr(self.single_viewer, 'rect_items', None):
            rect_count = len(self.single_viewer.rect_items)
            act_apply_rects = menu.addAction(f"✓ 사각형 {rect_count}개 이미지에 적용 (Enter)")
            act_apply_rects.triggered.connect(self.single_viewer.apply_rects)

            act_cancel_rects = menu.addAction("❌ 사각형 그리기 취소 (Esc)")
            act_cancel_rects.triggered.connect(self.single_viewer.cancel_rects)
            menu.addSeparator()

        # 단일 뷰어 모드이고 형광펜들이 그려진 경우
        if self.stack.currentWidget() == self.single_viewer and getattr(self.single_viewer, 'highlight_items', None):
            hl_count = len(self.single_viewer.highlight_items)
            act_apply_hl = menu.addAction(f"✓ 형광펜 {hl_count}개 이미지에 적용 (Enter)")
            act_apply_hl.triggered.connect(self.single_viewer.apply_highlights)

            act_cancel_hl = menu.addAction("❌ 형광펜 칠하기 취소 (Esc)")
            act_cancel_hl.triggered.connect(self.single_viewer.cancel_highlights)
            menu.addSeparator()

        # 단일 뷰어 모드이고 마우스로 영역이 선택된 경우 (최상단에 크롭 저장 메뉴 배치)
        if self.stack.currentWidget() == self.single_viewer and self.single_viewer.has_selection():
            sel_rect = self.single_viewer.get_selection_image_rect()
            orig_w, orig_h = sel_rect.width(), sel_rect.height()
            scr_w, scr_h = self.single_viewer.get_selection_screen_size()

            title_sel = menu.addAction(f"✂️ 선택 영역 작업 ({orig_w} × {orig_h} px):")
            title_sel.setEnabled(False)

            act_crop_direct = menu.addAction(f"✂️ 이 영역으로 즉시 크롭 (Enter / 더블클릭)")
            act_crop_direct.triggered.connect(self.single_viewer.apply_crop)

            act_cutout_v = menu.addAction("✂️ 구간 삭제 - 위/아래 이어붙이기 (Shift+Delete)")
            act_cutout_v.triggered.connect(lambda: self.single_viewer.apply_cutout('vertical'))

            act_cutout_h = menu.addAction("✂️ 구간 삭제 - 좌/우 이어붙이기")
            act_cutout_h.triggered.connect(lambda: self.single_viewer.apply_cutout('horizontal'))

            act_save_orig = menu.addAction(f"💾 원본 size로 다른 이름으로 저장... ({orig_w} × {orig_h} px)")
            act_save_orig.triggered.connect(self.single_viewer.save_selection_original)

            act_save_scr = menu.addAction(f"🖼️ 화면에 보이는 size로 다른 이름으로 저장... ({scr_w} × {scr_h} px)")
            act_save_scr.triggered.connect(self.single_viewer.save_selection_screen)

            menu.addSeparator()

            act_copy_orig = menu.addAction("📋 선택 영역 클립보드 복사 (원본 크기)")
            act_copy_orig.triggered.connect(lambda: self.single_viewer.copy_selection_to_clipboard(original=True))

            act_copy_scr = menu.addAction("📋 선택 영역 클립보드 복사 (화면 크기)")
            act_copy_scr.triggered.connect(lambda: self.single_viewer.copy_selection_to_clipboard(original=False))

            act_clear_sel = menu.addAction("❌ 선택 영역 해제 (Esc)")
            act_clear_sel.triggered.connect(self.single_viewer.clear_selection)

            menu.addSeparator()

        title_act = menu.addAction(f"🖼️ 선택된 {len(targets)}개 이미지 작업:")
        title_act.setEnabled(False)
        menu.addSeparator()

        act_print = menu.addAction("🖨️ 인쇄 (N-Up 분할 및 미리보기)...")
        act_print.triggered.connect(self.open_print_dialog)
        menu.addSeparator()

        act_cw = menu.addAction("↷ 시계 90도 회전")
        act_cw.triggered.connect(lambda: self.run_rotate(90))

        act_ccw = menu.addAction("↶ 반시계 90도 회전")
        act_ccw.triggered.connect(lambda: self.run_rotate(-90))

        act_180 = menu.addAction("🔄 180도 회전")
        act_180.triggered.connect(lambda: self.run_rotate(180))
        menu.addSeparator()

        act_comp = menu.addAction("📦 997KB 이하 압축 (ImageMagick)")
        act_comp.triggered.connect(self.run_compress_extent)

        act_resize = menu.addAction("📐 가로 1024px 리사이즈")
        act_resize.triggered.connect(self.run_resize_width)

        act_border = menu.addAction("🔲 테두리(1px) 넣기")
        act_border.triggered.connect(self.run_add_border)

        act_jpg = menu.addAction("🖼️ PNG/HEIC → JPG 변환")
        act_jpg.triggered.connect(self.run_convert_jpg)

        act_jpeg_to_jpg = menu.addAction("🖼️ jpeg ➔ jpg 확장자 변경")
        act_jpeg_to_jpg.triggered.connect(self.run_jpeg_to_jpg)
        menu.addSeparator()

        act_rename = menu.addAction("✏️ 이름 바꾸기 (F2)...")
        act_rename.triggered.connect(self.rename_current_file)

        act_del = menu.addAction("🗑️ 삭제 (Delete)")
        act_del.triggered.connect(self.delete_current_file)

        menu.exec(event.globalPos())

    def show_about(self):
        msg = (
            "<b>K-See Studio (케이씨 스튜디오)</b><br>"
            "버전: 1.0.0 (2026-10-20)<br><br>"
            "• <b>광고 없는 초경량 독립형 이미지 뷰어</b><br>"
            "• <b>Enter 키</b>: 단일 뷰 ↔ 폴더 내 전체 썸네일 바둑판 그리드 즉시 전환<br>"
            "• <b>다중 이미지 인쇄</b>: 1장 / 2장 / 4장(2×2) / 9장 분할 배치 및 실시간 미리보기<br>"
            "• <b>ImageMagick 내장 연동</b>: 997KB 맞춤 압축, 1024px 리사이즈, 회전, 테두리, 포맷 변환<br><br>"
            "제작: Antigravity Pair-Programming"
        )
        QMessageBox.about(self, "K-See Studio 정보", msg)


# ----------------------------------------------------------------------
# 8. 메인 진입점
# ----------------------------------------------------------------------
def main():
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("KSeeStudio.App")
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setApplicationName("KSeeStudio")
    app.setOrganizationName("KSeeStudio")

    # High DPI 지원
    font = app.font()
    font.setFamily("Malgun Gothic")
    font.setPointSize(9)
    app.setFont(font)

    start_file = None
    if len(sys.argv) > 1:
        start_file = os.path.abspath(sys.argv[1])

    # 단일 인스턴스 (Single Instance IPC) 처리: 기존 창에서 이미지 교체 열기 (알씨/꿀뷰 스타일)
    settings = KSeeSettings.load()
    allow_multi = settings.get("allow_multi_instance", False)
    local_server = None
    server_name = "KSeeStudio_SingleInstanceServer"

    if not allow_multi:
        socket = QLocalSocket()
        socket.connectToServer(server_name)
        if socket.waitForConnected(500):
            # 이미 기존 창이 실행 중임: 새 파일 경로 전달 후 즉시 종료
            msg = {"file": start_file}
            data = json.dumps(msg, ensure_ascii=False).encode("utf-8")
            socket.write(data)
            socket.flush()
            socket.waitForBytesWritten(1000)
            socket.disconnectFromServer()
            if sys.platform == "win32":
                try:
                    ctypes.windll.user32.AllowSetForegroundWindow(-1)
                except Exception:
                    pass
            sys.exit(0)

        # 연결 실패: 기존 고스트 소켓 파이프 정리 후 마스터 서버로 대기
        QLocalServer.removeServer(server_name)
        local_server = QLocalServer()
        if not local_server.listen(server_name):
            QLocalServer.removeServer(server_name)
            local_server.listen(server_name)

    win = KSeeMainWindow(start_path=start_file)

    if local_server:
        def _on_new_instance_connection():
            client_socket = local_server.nextPendingConnection()
            if not client_socket:
                return

            def _read_data():
                try:
                    raw_data = client_socket.readAll().data()
                    if raw_data:
                        msg = json.loads(raw_data.decode("utf-8"))
                        ext_file = msg.get("file")
                        if ext_file and os.path.exists(ext_file):
                            win.open_path(ext_file)
                    win.bring_to_front()
                except Exception as e:
                    print(f"[SingleInstance IPC Error] {e}", file=sys.stderr)
                finally:
                    client_socket.close()

            client_socket.readyRead.connect(_read_data)
            if client_socket.bytesAvailable() > 0:
                _read_data()

        local_server.newConnection.connect(_on_new_instance_connection)

    win.showMaximized()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()

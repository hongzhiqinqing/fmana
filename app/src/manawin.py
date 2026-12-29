from PyQt5.QtWidgets import QWidget, QLabel,QLineEdit,QTextEdit,QPushButton,QSizePolicy,QCheckBox,QScrollArea,QRadioButton,QButtonGroup
from PyQt5.QtWidgets import QVBoxLayout, QHBoxLayout, QFormLayout
from PyQt5.QtWidgets import QStyle
from PyQt5.QtWidgets import QDialog, QComboBox, QFileDialog, QMessageBox, QLayout
from PyQt5.QtWidgets import QListWidget, QInputDialog
from PyQt5.QtWidgets import QStyledItemDelegate, QListView
from PyQt5.QtWidgets import QFrame, QGridLayout, QApplication, QGraphicsScene, QGraphicsView, QGraphicsPixmapItem
from PyQt5.QtWidgets import QColorDialog, QGroupBox
from PyQt5.QtCore import (QTimer,QElapsedTimer,Qt,QPointF,QSizeF,QRectF,QUrl,QPropertyAnimation,QEasingCurve,
                          pyqtProperty,pyqtSignal,QObject,QEvent,QThread,QPoint,QRect)
from PyQt5.QtGui import QIcon, QPixmap, QPainter, QColor, QPen, QRadialGradient, QPainterPath, QImage, QPolygonF, QFont, QCursor, QImageReader
# 视频壁纸: 用 QtMultimedia + QGraphicsVideoItem 直接渲染(系统硬件解码, CPU 占用低),
# 不再用 OpenCV 在后台线程逐帧解码转 QImage。
from PyQt5.QtMultimedia import QMediaPlayer, QMediaContent
from PyQt5.QtMultimediaWidgets import QGraphicsVideoItem

import sys
import os
import math
import json
import ctypes
import shutil
import subprocess
import configure
import sftp
import watch
import rdemp
import upgrade
import threading
import weakref
import notice
import hashlib
from collections import OrderedDict

_CV2 = None             # 惰性加载的 OpenCV 模块(仅确需提取视频首帧/问分辨率时才 import)
_CV2_TRIED = False


def _get_cv2():
    """惰性加载 OpenCV: 仅在确需提取视频首帧/取得原生分辨率时才 import, 避免进程启动即常驻
    数十上百 MB 的 OpenCV 原生 DLL(这是内存基线偏高的主要来源之一)。未装/导入失败返回 None。"""
    global _CV2, _CV2_TRIED
    if _CV2_TRIED:
        return _CV2
    _CV2_TRIED = True
    try:
        import cv2      # opencv-python-headless: 仅用于视频首帧缩略图
        _CV2 = cv2
    except Exception:
        _CV2 = None
    return _CV2

NL = chr(10)            # 换行符(避免跨平台/PyInstaller 转义问题)

# 壁纸支持的文件类型：
# - 图片保留原始扩展名(.jpg/.jpeg/.png/.bmp/.webp)；底图按文件内容解码, 扩展名不影响显示
# - 视频保留原始容器扩展名(.mp4/.avi/.mkv/.mov/.wmv), 避免误改名导致无法解码
# 壁纸选择用 wallpaper-name(文件名) 稳定记录, 增删壁纸后序号错位也不会把选中的壁纸换掉/变黑
VIDEO_EXTS = (".mp4", ".mov", ".avi", ".mkv", ".wmv")
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".bmp", ".webp")
_SUPPORTED_EXTS = IMAGE_EXTS + VIDEO_EXTS


def _force_media_foundation():
    """Windows 下强制 QtMultimedia 使用 Media Foundation(WMF)后端。

    PyQt5/Qt 5 在 Windows 同时自带两个媒体后端插件:
      - dsengine.dll  -> DirectShow
      - wmfengine.dll -> Windows Media Foundation
    Qt 默认会选到 DirectShow; 而经典 DirectShow 能否播 H.264 取决于系统是否装了
    第三方 H.264 解码器(fdshow / K-Lite / LAV 等), 没有时装 H.264 会失败并报
    0x80040266(DirectShowPlayerService::doRender: VFW_E_CANNOT_RENDER)。
    Windows 自带的 Media Foundation 自带 "Microsoft H.264 解码器" MFT,
    因此这里把 dsengine.dll 改名停用, 让 Qt 只剩 MF 后端可选, H.264 壁纸即可播放。

    幂等: 重复调用无副作用。改名失败(权限/被占用)只提示, 不向上抛。
    必须在创建第一个 QMediaPlayer 之前调用(Qt 懒加载插件时才会决定后端)。
    """
    if not sys.platform.startswith("win"):
        return
    try:
        from PyQt5.QtCore import QLibraryInfo
        dll = os.path.join(QLibraryInfo.location(QLibraryInfo.PluginsPath),
                           "mediaservice", "dsengine.dll")
    except Exception as e:
        print("媒体后端: 定位 dsengine.dll 失败:", e)
        return
    disabled = dll + ".disabled"
    if not os.path.isfile(dll):
        return                             # 本就不存在(或已停用)
    try:
        os.rename(dll, disabled)
        print("媒体后端: 已停用 DirectShow(dsengine.dll), 强制 Media Foundation 解码")
    except Exception as e:
        print("媒体后端: 停用 dsengine.dll 失败, 可能仍走 DirectShow:", e)



def _is_video_file(path):
    """按扩展名判断是否为支持的视频文件"""
    return bool(path) and os.path.splitext(str(path))[1].lower() in VIDEO_EXTS


def _is_image_file(path):
    """按扩展名判断是否为支持的图片文件"""
    return bool(path) and os.path.splitext(str(path))[1].lower() in IMAGE_EXTS


def _pixmap_is_blank(pix, threshold=16, dark_frac=0.92):
    """判断一张图是否\"全黑/空\"。

    Windows 上用 Media Foundation + 硬件解码时, QGraphicsVideoItem 的视频画面常经
    DXVA/D3D overlay 渲染, viewport().grab() 捕获不到视频面, 返回的是纯黑/空图。
    这里采样网格统计近黑像素占比: 若占比 ≥ dark_frac, 判定为空白图。
    用于视频循环回跳的过渡帧: 抓到黑图就回退到首帧兜底图, 杜绝\"每次循环遮罩是黑的\"。
    """
    if pix is None or pix.isNull():
        return True
    img = pix.toImage()
    if img.isNull():
        return True
    w, h = img.width(), img.height()
    if w <= 0 or h <= 0:
        return True
    step_x = max(1, w // 48)
    step_y = max(1, h // 48)
    dark = total = 0
    y = 0
    while y < h:
        x = 0
        while x < w:
            c = img.pixel(x, y)
            total += 1
            r = (c >> 16) & 0xFF
            g = (c >> 8) & 0xFF
            b = c & 0xFF
            if (r + g + b) / 3.0 < threshold:
                dark += 1
            x += step_x
        y += step_y
    return total > 0 and (dark / float(total)) >= dark_frac


def _load_bg_pixmap(path, target_w=0, target_h=0):
    """加载静态壁纸用作窗口底图(图片壁纸 / 视频壁纸的兜底底图)。

    与缩略图不同, 这里要以清晰为主: 用 QImageReader 按文件内容解码(扩展名不影响显示),
    自动按 EXIF 校正方向; 源图过大时先等比降采样到约 2 倍目标(默认 3840 上限),
    避免超大源图分配接近内存上限的 QPixmap, 导致加载后黑屏/铺不满。
    加载失败返回空 QPixmap(调用方兜底)。
    """
    if not path or not os.path.isfile(path):
        return QPixmap()
    try:
        rd = QImageReader(path)
        rd.setAutoTransform(True)              # 按 EXIF 方向自动旋转
        sz = rd.size()
        if not sz.isValid() or sz.width() <= 0 or sz.height() <= 0:
            return QPixmap()
        cap = 3840
        if target_w > 0 or target_h > 0:
            cap = 2 * max(int(target_w), int(target_h), 1920)
        if sz.width() > cap or sz.height() > cap:
            rd.setScaledSize(sz.scaled(cap, cap, Qt.KeepAspectRatio))
        img = rd.read()
        if img is None or img.isNull():
            return QPixmap()
        return QPixmap.fromImage(img)
    except Exception as e:
        print("壁纸底图加载失败:", path, repr(e))
        return QPixmap()


def _video_first_frame(path, max_w=0, max_h=0):
    """提取视频第一帧作为预览缩略图: OpenCV 解码 → BGR 转 QImage(必要时等比缩小到 max 上限)。
    未安装 OpenCV / 文件打不开 / 无帧时返回 None(调用方回退到"视频"占位符)。"""
    cv2 = _get_cv2()
    if cv2 is None:
        return None
    cap = None
    try:
        cap = cv2.VideoCapture(path)
        if not cap.isOpened():
            return None
        ok, frame = cap.read()
        if not ok or frame is None:
            return None
        h, w = frame.shape[0], frame.shape[1]
        if max_w > 0 and max_h > 0 and (w > max_w or h > max_h):
            scale = min(max_w / float(w), max_h / float(h))
            frame = cv2.resize(frame,
                               (max(1, int(w * scale)), max(1, int(h * scale))),
                               interpolation=cv2.INTER_AREA)
            h, w = frame.shape[0], frame.shape[1]
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        qimg = QImage(rgb.data, w, h, rgb.strides[0], QImage.Format_RGB888)
        return qimg.copy()          # 拷贝出独立数据(线程内 buffer 会复用/释放)
    except Exception as e:
        print("视频首帧提取失败:", path, repr(e))
        return None
    finally:
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass


def _video_native_size(path):
    """返回视频原生分辨率 (w, h); 未装 OpenCV / 打不开 / 无尺寸返回 (0, 0)。
    用 OpenCV 提前问出真实分辨率: QtMultimedia 的 nativeSizeChanged 有时很晚才到(或个别
    后端一直不报), 先手动 seed 给渲染层, 保证视频从第一帧起就按 cover 铺满, 不会 letterbox。"""
    cv2 = _get_cv2()
    if cv2 is None:
        return 0, 0
    cap = None
    try:
        cap = cv2.VideoCapture(path)
        if not cap.isOpened():
            return 0, 0
        return int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    except Exception as e:
        print("视频尺寸获取失败:", path, repr(e))
        return 0, 0
    finally:
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass


# ---- 缩略图: 解码后持久化保存到本地 Thumbnail 目录(磁盘), 不再常驻大内存缓存 ----
# 生成一次落盘, 之后随时从磁盘读, 大幅降低常驻内存(旧实现是 512 张 QPixmap 全放在内存)。
# 源壁纸增删改(路径/mtime 变化)会让缩略图自动失效, 下次访问时重新生成。
# 内存只保留一个很小的 QPixmap 热缓存(上限 _INMEM_MAX), 装不下就从磁盘即时读。
_THUMB_LOCK = threading.Lock()
_INMEM_CACHE = OrderedDict()   # 内存 QPixmap 热缓存(有界 LRU)
_INMEM_MAX = 48                # 热缓存上限: 只留最近打开/生成的几张, 避免撑爆内存
_THUMB_INFLIGHT = set()        # 正在被后台线程生成缩略图的壁纸(规范化绝对路径)
_THUMB_MAX = 640               # 缩略图解码/保存的最大边长(预览框仅 160x100, 留 4 倍裕量抗高 DPI)


def _norm(path):
    return os.path.normcase(os.path.abspath(path)) if path else ""


def _thumb_dir_for(path):
    """缩略图目录: 壁纸目录的同级 Thumbnail(壁纸在 <base>/bg → <base>/Thumbnail)。
    目录不存在则创建(磁盘缩略图落盘处)。"""
    bg = os.path.dirname(path) if path else ""
    if os.path.basename(bg).lower() == "bg":
        base = os.path.dirname(bg)
    else:
        base = bg
    d = os.path.join(base, "Thumbnail")
    try:
        os.makedirs(d, exist_ok=True)
    except OSError as e:
        print("创建缩略图目录失败:", d, repr(e))
    return d


def _thumb_rel(path):
    """返回某壁纸对应的缩略图文件路径(按规范化绝对路径的 MD5 命名, 稳定、不依赖源文件名,
    可安全容纳含特殊字符的壁纸名; 不含源 mtime/size, 内容变更时直接覆盖同名文件, 不留孤儿)。"""
    h = hashlib.md5(_norm(path).encode("utf-8")).hexdigest()
    d = _thumb_dir_for(path)
    return os.path.join(d, h + ".jpg")


def _thumb_fresh(tf, path):
    """缩略图是否仍有效: 存在、非空、生成时间不早于源壁纸修改时间(源被改→自动失效重生成)。"""
    try:
        t = os.stat(tf)
    except OSError:
        return False
    if t.st_size <= 0:
        return False
    try:
        src_mtime = os.path.getmtime(path)
    except OSError:
        return False
    return t.st_mtime >= src_mtime


def _thumb_file_for(path):
    """返回 (缩略图文件路径, 是否有效未过期)。源文件读不到时返回 (None, False)。"""
    try:
        src = os.stat(path)
    except OSError:
        return None, False
    tf = _thumb_rel(path)
    try:
        t = os.stat(tf)
    except OSError:
        fresh = False
    else:
        fresh = t.st_size > 0 and t.st_mtime >= src.st_mtime
    return tf, fresh


def _mem_get(path):
    key = _norm(path)
    with _THUMB_LOCK:
        pix = _INMEM_CACHE.get(key)
        if pix is not None:
            _INMEM_CACHE.move_to_end(key)   # 触碰即置为最近使用
        return pix


def _mem_store(path, pix):
    with _THUMB_LOCK:
        key = _norm(path)
        _INMEM_CACHE[key] = pix
        _INMEM_CACHE.move_to_end(key)
        while len(_INMEM_CACHE) > _INMEM_MAX:
            _INMEM_CACHE.popitem(last=False)


def _mark_inflight(path):
    if path:
        with _THUMB_LOCK:
            _THUMB_INFLIGHT.add(_norm(path))


def _unmark_inflight(path):
    if path:
        with _THUMB_LOCK:
            _THUMB_INFLIGHT.discard(_norm(path))


def _thumb_inflight(path):
    if not path:
        return False
    with _THUMB_LOCK:
        return _norm(path) in _THUMB_INFLIGHT


def _save_thumb_file(path, img):
    """把已解码的 QImage 保存为壁纸缩略图(jpg)落盘; 成功返回文件路径, 失败返回 None。
    可在后台线程调用(QImage.save 不依赖 GUI 线程)。"""
    try:
        tf = _thumb_rel(path)
        if not img.isNull() and img.save(tf, "JPG", 85):
            return tf if os.path.isfile(tf) else None
    except Exception as e:
        print("保存壁纸缩略图失败:", path, repr(e))
    return None


def delete_thumb(path):
    """删除壁纸缩略图: 移除磁盘文件 + 清理内存热缓存/后台标记(与 delete_wallpaper 联动)。"""
    if not path:
        return
    n = _norm(path)
    with _THUMB_LOCK:
        _INMEM_CACHE.pop(n, None)
        _THUMB_INFLIGHT.discard(n)
    try:
        tf = _thumb_rel(path)
        if os.path.isfile(tf):
            os.remove(tf)
    except Exception:
        pass


def _decode_image_scaled(path):
    """低分辨率解码图片(返回 QImage): QImageReader 按最大边长 640 缩放输出, 并自动按 EXIF 校正。
    可在后台线程调用(QImage 可跨线程, QPixmap 不行)。失败返回 None。"""
    try:
        rd = QImageReader(path)
        rd.setAutoTransform(True)                     # 手机竖拍照片按 EXIF 自动转正
        sz = rd.size()
        if sz.isValid() and sz.width() > 0 and sz.height() > 0:
            rd.setScaledSize(sz.scaled(_THUMB_MAX, _THUMB_MAX, Qt.KeepAspectRatio))
        return rd.read()
    except Exception as e:
        print("壁纸缩略图解码失败:", path, repr(e))
        return None


def _cached_thumb(path, generate=True):
    """取壁纸缩略图(QPixmap)。优先读磁盘缩略图文件(命中直接返回, 不重复解码):
    - 内存热缓存命中 → 直接返回;
    - 磁盘缩略图有效且 generate=True → 从磁盘加载并写入内存热缓存;
    - 无有效缩略图且 generate=True → 同步解码源壁纸(图片用 QImageReader / 视频用 OpenCV 首帧)
      生成并落盘(新增壁纸/缺失缩略图时由调用方保证补齐);
    - 后台线程正在生成该壁纸 → 返回空 QPixmap(占位图, 完成后经 thumbReady 自动刷新)。
    generate=False 仅用于判断是否有缩略图, 不触发解码。失败返回空 QPixmap。"""
    if not path:
        return QPixmap()
    if not os.path.isfile(path):
        return QPixmap()
    pix = _mem_get(path)
    if pix is not None:
        return pix
    try:
        tf, fresh = _thumb_file_for(path)
    except Exception:
        tf, fresh = None, False
    if fresh and generate:
        try:
            if tf and os.path.isfile(tf):
                pix = QPixmap(tf)                     # 从磁盘读已生成好的缩略图
                if not pix.isNull():
                    _mem_store(path, pix)
                    return pix
        except Exception:
            pass
    if not generate:
        return QPixmap()
    if _thumb_inflight(path):
        return QPixmap()      # 后台线程正在生成: 先显示占位图, 完成后 thumbReady 自动刷新
    pix = QPixmap()
    img = None
    if _is_video_file(path):
        img = _video_first_frame(path, _THUMB_MAX, _THUMB_MAX)
    else:
        img = _decode_image_scaled(path)
    if img is not None and not img.isNull():
        _save_thumb_file(path, img)      # 落盘持久化
        pix = QPixmap.fromImage(img)
    _mem_store(path, pix)
    return pix


def clear_thumb_cache():
    """清空内存热缓存与磁盘缩略图(测试 / 极端场景用)。"""
    with _THUMB_LOCK:
        keys = list(_INMEM_CACHE.keys())
        _INMEM_CACHE.clear()
    for k in keys:
        try:
            tf = _thumb_rel(k)
            if os.path.isfile(tf):
                os.remove(tf)
        except Exception:
            pass


class _ThumbScanWorker(QObject):
    """后台缩略图生成任务(在独立 QThread 中运行): 逐张检查壁纸缩略图, 缺失或过期的
    直接在后台解码源壁纸(QImage)并保存到磁盘 Thumbnail 目录, 完成后发 ready(path)。
    解码+落盘全程在后台, 不影响主界面加载与响应。"""

    ready = pyqtSignal(str)     # (规范化绝对路径) 该壁纸缩略图已生成到磁盘
    finished = pyqtSignal()

    def __init__(self, paths):
        super().__init__()
        self._paths = list(paths)
        self._stop = False

    def stop(self):
        self._stop = True

    def run_preload(self):
        """线程入口: 依次补齐缺失/过期的壁纸缩略图, 完成后发 finished。"""
        try:
            for p in self._paths:
                if self._stop:
                    break
                try:
                    _, fresh = _thumb_file_for(p)
                except Exception:
                    fresh = False
                if fresh:
                    continue                     # 磁盘已有有效缩略图, 无需重生成
                img = None
                try:
                    _mark_inflight(p)            # 弹窗看到它时只显示占位图, 不重复同步解码
                    if _is_video_file(p):
                        img = _video_first_frame(p, _THUMB_MAX, _THUMB_MAX)
                    else:
                        img = _decode_image_scaled(p)
                    if img is not None and not img.isNull():
                        if _save_thumb_file(p, img):   # 落盘持久化
                            try:
                                self.ready.emit(_norm(p))   # 队列投递 → 主线程 _ThumbManager._on_ready
                            except Exception:
                                pass
                finally:
                    _unmark_inflight(p)
        finally:
            try:
                self.finished.emit()
            except Exception:
                pass


class _ThumbManager(QObject):
    """进程级缩略图后台预载单例:
    - start_once(bg_dir): 空闲启动一个低优先级后台线程扫描/解码全部壁纸, 不阻塞主页面;
    - thumbReady(path, pix): 每张壁纸解码完成时广播, 让已打开的缩略图格即时刷新占位图为真实缩略图。
    """

    thumbReady = pyqtSignal(str, object)   # (规范化绝对路径, QPixmap)

    _instance = None

    @classmethod
    def instance(cls):
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self):
        super().__init__()
        self._thread = None
        self._started = False

    def start_once(self, bg_dir):
        """进程打开后调用一次: 后台预生成壁纸缩略图缓存。已在运行/已启动则忽略。"""
        if self._started:
            return
        self._started = True
        paths = []
        if os.path.isdir(bg_dir):
            for name in os.listdir(bg_dir):
                p = os.path.join(bg_dir, name)
                try:
                    if os.path.isfile(p) and os.path.splitext(name)[1].lower() in _SUPPORTED_EXTS:
                        paths.append(p)
                except Exception:
                    continue
        if not paths:
            return                                   # 无壁纸: 无需后台预载
        # 把“缺少有效缩略图”的壁纸标记为“后台正在生成”: 这样即便预载刚启动用户就打开弹窗,
        # 也不会在主线程重复同步解码(显示占位图即可), 弹窗瞬时弹出, 缩略图随后台逐张完成实时补上;
        # 已在磁盘有有效缩略图的壁纸不标记, 弹窗直接从磁盘即时读, 无需占位。
        with _THUMB_LOCK:
            for p in paths:
                try:
                    _, fresh = _thumb_file_for(p)
                except Exception:
                    fresh = False
                if not fresh:
                    _THUMB_INFLIGHT.add(_norm(p))
        self._thread = QThread(self)
        self._worker = _ThumbScanWorker(paths)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run_preload)
        self._worker.finished.connect(self._thread.quit)
        self._worker.finished.connect(self._worker.deleteLater)
        self._thread.finished.connect(self._thread.deleteLater)
        self._worker.ready.connect(self._on_ready)     # 队列连接 → 主线程执行
        self._thread.start()
        try:
            self._thread.setPriority(QThread.LowPriority)   # 低优先级: 不抢主页面 CPU
        except Exception:
            pass

    def _on_ready(self, path):
        """主线程: 后台已把该壁纸缩略图落盘, 从磁盘读成 QPixmap 写入内存热缓存并广播给已打开的格子。"""
        try:
            pix = QPixmap(_thumb_rel(path)) if path else QPixmap()
            if pix.isNull() and path:
                pix = _cached_thumb(path, generate=False)   # 兜底: 磁盘不可读则回退(不重编码)
            if not pix.isNull():
                _mem_store(path, pix)
            self.thumbReady.emit(_norm(path), pix)
        except Exception:
            pass


class HeartbeatCircle(QWidget):
    """360 管家风格心跳球：透明圆环，心跳波形沿圆周起伏（波峰外凸、波谷内凹），触发按钮内嵌于圆心；心跳时波形整体起伏并向外扩散脉冲环"""

    # 一个心动周期波形折点（x：周期内比例 0~1；y：归一化振幅，上正下负）
    _BEAT = [
        (0.000, 0.00), (0.085, 0.12), (0.140, 0.00),                   # P 波
        (0.250, 0.00),
        (0.270, -0.30), (0.290, 1.30), (0.312, -0.35), (0.335, 0.00),  # QRS 波群
        (0.440, 0.00),
        (0.560, 0.34), (0.650, 0.00),                                  # T 波
        (1.000, 0.00),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(180, 180)               # 圆形放大五分之一（150 → 180）
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)  # 铺满所在区域并居中
        self._timer = QTimer(self)
        self._timer.setInterval(33)             # 约 30 帧/秒
        self._timer.timeout.connect(self._tick)
        self._running = False
        self._bpm = 72.0                        # 心率（次/分钟）
        self._beat = 0.0                        # 心动周期相位 0~1（每跳归零）

        # 配色(样式): 外圈/波形/脉冲环等蓝系主色, 由个性化弹窗里的样式配置驱动,
        # 默认与“心跳外圈”默认样式(homebeat)一致 —— 120,185,245(#78B9F5)。
        self._ring_color = QColor(120, 185, 245)

        # 展示样式: heartbeat=心跳(默认) / snowflake=雪花。由 apply_wave_style 切换。
        self._style = "heartbeat"
        self._angle = 0.0               # 雪花/旋转元素的角度(度), 仅雪花样式运行时递增

    def set_style(self, style):
        """切换展示样式: heartbeat(心跳) / snowflake(雪花)。非法输入忽略。"""
        if style in ("heartbeat", "snowflake"):
            self._style = style
            self.update()

    def set_ring_color(self, color):
        """设置心跳外圈/波形的主色(QColor), 重绘。非法输入忽略。"""
        if color is not None and color.isValid():
            self._ring_color = QColor(color)
            self.update()

    def start_wave(self):
        self._running = True
        self._timer.start()

    def stop_wave(self):
        self._running = False
        self._timer.stop()
        self.update()

    def is_running(self):
        return self._running

    def _tick(self):
        dt = 1.0 / 30.0
        if self._style == "snowflake":
            # 雪花样式: 缓慢持续旋转(约 13.5°/秒), 使“雪花旋转”清晰可见
            self._angle = (self._angle + 0.45) % 360.0
        else:
            self._beat += self._bpm / 60.0 * dt     # 72bpm → 每跳约 0.83 秒
            if self._beat >= 1.0:
                self._beat -= 1.0                   # 完成一跳，进入下一周期
        self.update()

    def _amplitude_at(self, fx):
        """对心动周期折点线性插值，返回 0~1 相位 fx 处的归一化振幅（上正下负）"""
        pts = self._BEAT
        if fx <= pts[0][0]:
            return pts[0][1]
        for i in range(len(pts) - 1):
            x0, y0 = pts[i]
            x1, y1 = pts[i + 1]
            if fx <= x1:
                t = (fx - x0) / (x1 - x0)
                return y0 + (y1 - y0) * t
        return pts[-1][1]

    def _build_ecg_ring_path(self, cx, cy, r, band_h):
        """把心跳波形沿圆周展开：波峰向外凸、波谷向内凹，波形贴在圆形边框上起伏"""
        path = QPainterPath()
        n = 200                          # 圆周细分点数（越大越平滑）
        for i in range(n + 1):
            fx = i / n                   # 一个心动周期绕圆一整圈
            amp = self._amplitude_at(fx)
            ang = 2.0 * math.pi * fx
            rad = r + amp * band_h
            px = cx + rad * math.cos(ang)
            py = cy - rad * math.sin(ang)
            if i == 0:
                path.moveTo(px, py)
            else:
                path.lineTo(px, py)
        return path

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        w, h = self.width(), self.height()
        cx, cy = w / 2.0, h / 2.0
        base_r = (min(w, h) / 2.0 - 8) * 0.9     # 圆形放大五分之一（0.75 → 0.9）

        # 每次心跳球微微“鼓”一下（缩放脉冲）
        if self._running:
            pulse = 1.0 - self._beat            # 每跳 1→0 衰减
            r = base_r * (1.0 + 0.02 * pulse)
        else:
            r = base_r

        # 外圈柔光环：中间透明，仅边缘一圈柔光（不影响中间透视）
        rc = self._ring_color
        # 由主色派生: 柔光=主色偏亮, 波形主线/脉冲=主色加深, 保证样式配色统一
        glow_c = QColor(min(255, rc.red() + 20), min(255, rc.green() + 20),
                        min(255, rc.blue() + 20))
        dark_c = QColor(max(0, rc.red() - 40), max(0, rc.green() - 40),
                        max(0, rc.blue() - 40))
        painter.setPen(Qt.NoPen)
        glow = QRadialGradient(cx, cy, base_r * 1.2)
        glow.setColorAt(0.0, QColor(glow_c.red(), glow_c.green(), glow_c.blue(), 0))
        glow.setColorAt(0.55, QColor(glow_c.red(), glow_c.green(), glow_c.blue(), 0))
        glow.setColorAt(0.85, QColor(glow_c.red(), glow_c.green(), glow_c.blue(), 80))
        glow.setColorAt(1.0, QColor(glow_c.red(), glow_c.green(), glow_c.blue(), 0))
        painter.setBrush(glow)
        painter.drawEllipse(QRectF(cx - base_r * 1.2, cy - base_r * 1.2, base_r * 2.4, base_r * 2.4))

        if self._style == "snowflake":
            self._draw_snowflake(painter, cx, cy, r, rc, dark_c)
        else:
            # 圆形：中间改成透明，仅保留边框描边
            painter.setPen(QPen(QColor(rc.red(), rc.green(), rc.blue(), 255), 2.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(QRectF(cx - r, cy - r, r * 2, r * 2))

            # 心跳波形沿圆周波动：波峰外凸、波谷内凹，随每次心跳整体起伏一次
            band_h = r * 0.16
            if self._running:
                band_h *= 1.0 + 0.35 * (1.0 - self._beat)   # 每次心跳时波形起伏一次
            path = self._build_ecg_ring_path(cx, cy, r, band_h)
            painter.setPen(QPen(QColor(dark_c.red(), dark_c.green(), dark_c.blue(), 80), 5.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawPath(path)                  # 外晕（发光效果）
            painter.setPen(QPen(QColor(dark_c.red(), dark_c.green(), dark_c.blue(), 235), 2.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawPath(path)                  # 深色心电图主线

            # 播放时：每跳向外扩散一圈透明脉冲环（心跳波动）
            if self._running:
                p = self._beat
                ring_r = r * (1.0 + 0.30 * p)
                painter.setPen(QPen(QColor(rc.red(), rc.green(), rc.blue(), int(150 * (1.0 - p))), 3.0))
                painter.setBrush(Qt.NoBrush)
                painter.drawEllipse(QPointF(cx, cy), ring_r, ring_r)

        painter.end()

    def _draw_snowflake(self, painter, cx, cy, r, rc, dark_c):
        """雪花样式：六臂雪花沿圆周铺开, 运行时整体缓慢旋转并向外扩散闪光。
        - 六臂主骨 + 两侧分支(沿圆弧切线), 圆心留空(按钮内嵌);
        - 每臂叶尖点一颗小“冰点”, 运行时随旋转错位, 使旋转清晰可见。"""
        pen_w = max(2.5, r * 0.045)
        base = self._angle

        # 1) 主圆框(与心跳一致: 透明圆心)
        painter.setPen(QPen(QColor(rc.red(), rc.green(), rc.blue(), 255), 2.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(QRectF(cx - r, cy - r, r * 2, r * 2))

        arms = 6
        # 2) 六臂雪花主骨 + 分支(沿圆周展开)
        painter.setPen(QPen(QColor(dark_c.red(), dark_c.green(), dark_c.blue(), 235), pen_w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.setBrush(Qt.NoBrush)
        for k in range(arms):
            ang = base + (360.0 / arms) * k
            rad = math.radians(ang)
            # 主骨: 圆心→圆周 r*0.78
            tip_x = cx + (r * 0.78) * math.cos(rad)
            tip_y = cy + (r * 0.78) * math.sin(rad)
            painter.drawLine(QPointF(cx, cy), QPointF(tip_x, tip_y))
            # 两侧分支: 主骨中段分叉到圆周(像树杈)
            mid = 0.55
            mx = cx + (r * 0.78 * mid) * math.cos(rad)
            my = cy + (r * 0.78 * mid) * math.sin(rad)
            for s in (-1, 1):
                sa = rad + math.radians(28.0 * s)
                bl = r * 0.40
                painter.drawLine(QPointF(mx, my),
                                 QPointF(mx + bl * math.cos(sa), my + bl * math.sin(sa)))

        # 3) 中心小六角(圆心中空区背景, 画小一圈)
        hex_r = r * 0.42
        ener_pen_w = max(1.5, r * 0.022)
        painter.setPen(QPen(QColor(dark_c.red(), dark_c.green(), dark_c.blue(), 150), ener_pen_w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        inner = QPainterPath()
        for i in range(7):
            a = math.radians(i * 60.0 + base)
            px = cx + hex_r * math.cos(a)
            py = cy + hex_r * math.sin(a)
            if i == 0:
                inner.moveTo(px, py)
            else:
                inner.lineTo(px, py)
        painter.drawPath(inner)

        # 4) 旋转可观测点: 6 个“冰点”随已旋转角错位(不跟主骨同步), 让旋转清晰可见
        flake_pen = QPen(QColor(rc.red(), rc.green(), rc.blue(), 220), max(2.0, r * 0.03), Qt.SolidLine, Qt.RoundCap)
        for i in range(6):
            a = math.radians((i * 60.0) + base * 1.5)
            fr = r * 0.30
            fx = cx + fr * math.cos(a)
            fy = cy + fr * math.sin(a)
            painter.setPen(flake_pen)
            painter.setBrush(QColor(rc.red(), rc.green(), rc.blue(), 230))
            d = r * 0.05
            painter.drawEllipse(QPointF(fx, fy), d, d)

        # 5) 运行时: 向外扩散一圈旋转脉冲环(呼吸感)
        if self._running:
            p = self._beat
            if p > 0:
                ring_r = r * (1.0 + 0.22 * p)
                painter.setPen(QPen(QColor(rc.red(), rc.green(), rc.blue(), int(120 * (1.0 - p))), 3.0))
                painter.setBrush(Qt.NoBrush)
                painter.drawEllipse(QPointF(cx, cy), ring_r, ring_r)


class ToggleSwitch(QWidget):
    """左右拨动式开关：胶囊轨道 + 滑动圆钮，"开启/关闭"文字直接显示在按钮上"""

    toggled = pyqtSignal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._checked = False
        self._knob = 2.0               # 圆钮 x 坐标：2=左(关)，48=右(开)
        self._anim = QPropertyAnimation(self, b"knob")
        self._anim.setDuration(180)
        self._anim.setEasingCurve(QEasingCurve.InOutCubic)
        self.setFixedSize(76, 30)
        self.setCursor(Qt.PointingHandCursor)

    # --- 动画属性：圆钮位置 ---
    def knob(self):
        return self._knob

    def setKnob(self, v):
        self._knob = v
        self.update()

    knob = pyqtProperty(float, fget=knob, fset=setKnob)

    def isChecked(self):
        return self._checked

    def setChecked(self, checked, animate=True):
        self._checked = bool(checked)
        target = 48.0 if self._checked else 2.0
        if animate:
            self._anim.stop()
            self._anim.setStartValue(self._knob)
            self._anim.setEndValue(target)
            self._anim.start()
        else:
            self._knob = target
            self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.setChecked(not self._checked)
            self.toggled.emit(self._checked)
        super().mousePressEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        w, h = self.width(), self.height()

        # 轨道（胶囊）：开=绿色，关=灰
        track = QRectF(0, 0, w, h)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(70, 165, 95) if self._checked else QColor(196, 203, 211))
        painter.drawRoundedRect(track, h / 2.0, h / 2.0)

        # 滑动圆钮
        d = h - 4
        painter.setPen(QPen(QColor(255, 255, 255, 220), 1))
        painter.setBrush(QColor(255, 255, 255))
        painter.drawEllipse(QRectF(self._knob, 2, d, d))


class ImageReadyDialog(QDialog):
    """镜像传输完成弹窗：始终置顶提示。

    内容(自上而下):
        1) 设备下拉框(位于自动升级上方) -- 占用设备来自 rdemp.get_own_machines(machinename),
           支持手动输入目标 BMC 地址
        2) 设备地址栏(可编辑,手动输入优先)与属地栏(来自选中设备的 placename 字段)
        3) 自动升级滑动开关 + 右侧“保留配置”滑动开关(默认开启)
        4) 定制下拉框 -- 数据来自 ipmi.json 的 customize(name)
        5) CID 栏(只读)与账号/密码栏(两个独立输入框, 支持手动输入, 或由定制/设备自动填入)
        6) 按钮: “确认升级” / “取消升级”(替代默认确定/取消)

    手动输入记忆: 用户手动输入的设备地址/账号/密码会临时记录(类级变量, 会话内有效),
    下次再弹升级窗时优先预填展示。
    """

    # 上次手动输入的 设备地址/账号/密码(类级变量, 跨弹窗实例、会话内临时记忆;
    # None 表示尚未手动输入过, "" 表示手动清空过)
    last_manual_address = None
    last_manual_user = None
    last_manual_passwd = None

    def __init__(self, parent=None, conf=None, ipmi_conf=None):
        super().__init__(parent)
        self._conf = conf
        self._ipmi_conf = ipmi_conf
        self._devices = []
        self._programmatic = 0   # 程序性 setText 计数, >0 时不把内容当手动输入记录
        self._remembered_active = False  # 正在优先展示“上次手动输入的地址”时的状态标记
        self.setWindowTitle("镜像传输完成")
        self.setModal(True)
        # 始终置顶 + 对话框类型: 弹窗显示在最上层, 第一时间提示镜像已就绪
        self.setWindowFlags(self.windowFlags() | Qt.WindowStaysOnTopHint | Qt.Dialog)
        self.setMinimumWidth(480)

        # 1) 自动升级滑动开关(展示当前配置, 数据取自 auto-upgrade; 配置已在启动阶段加载到内存)
        self.auto_switch = ToggleSwitch()
        auto = bool(self._conf.auto_upgrade) if self._conf else False
        self.auto_switch.setChecked(auto, animate=False)

        # 2) 设备下拉框：弹窗前按自动升级开关状态，由 populate_devices 填充
        #    (数据来自 rdemp.get_own_machines 的 machinename)；默认置灰占位
        self.device_combo = QComboBox()
        # 支持手动输入目标 BMC 地址: 除下拉选择占用设备外, 可直接键入地址,
        # 后续“确认升级/保留配置”都以该地址为准(手动输入优先)
        self.device_combo.setEditable(True)
        self.device_combo.setInsertPolicy(QComboBox.NoInsert)
        self.device_combo.setPlaceholderText("选择设备或手动输入BMC地址")
        self.device_combo.addItem("（等待获取占用设备）")
        self.device_combo.setEnabled(False)
        # 自动升级开关关闭时设备栏置灰（仅视觉联动，不触发网络请求）
        self.auto_switch.toggled.connect(self._on_auto_toggled)

        # 3) 保留配置滑动开关(靠右, 默认开启)
        self.save_cfg_switch = ToggleSwitch()
        self.save_cfg_switch.setChecked(True, animate=False)   # 默认保留配置

        # 设备地址栏(可编辑): 展示下拉框选中设备的地址, 也允许手动输入/修改目标 BMC 地址
        self.device_address_line = QLineEdit()
        self.device_address_line.setPlaceholderText("选择设备后自动填入, 也可手动输入地址")

        # 属地栏(只读): 展示选中设备的属地(来自 placename 字段)
        self.region_line = QLineEdit()
        self.region_line.setReadOnly(True)
        self.region_line.setPlaceholderText("属地")

        # 4) 定制下拉框: 数据来自 ipmi.json 的 customize(name 显示, itemData 存完整项)
        self.customize = list(getattr(self._ipmi_conf, "customize", []) or [])
        self.customize_combo = QComboBox()
        for item in self.customize:
            self.customize_combo.addItem(str(item.get("name", "")), item)
        # CID 与账户密码栏: 展示选定制项的 cid / user / passwd;
        # 账号密码分成两个独立输入框: 账号栏与密码栏均可编辑,
        # 支持手动输入, 也会由定制下拉(或设备数据)自动填入。
        self.cid_line = QLineEdit()
        self.cid_line.setReadOnly(True)
        self.cid_line.setPlaceholderText("CID")
        self.user_line = QLineEdit()
        self.user_line.setPlaceholderText("选择定制后自动填入, 也可手动输入账号")
        self.passwd_line = QLineEdit()
        self.passwd_line.setPlaceholderText("选择定制后自动填入, 也可手动输入密码")

        form = QFormLayout()
        form.setSpacing(10)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        # 设备下拉框位于自动升级上方
        form.addRow("设备", self.device_combo)
        form.addRow("设备地址", self.device_address_line)
        form.addRow("属地", self.region_line)
        # 自动升级 + 保留配置(靠右)
        auto_row = QHBoxLayout()
        auto_row.addWidget(self.auto_switch)
        auto_row.addStretch(1)                  # 将“保留配置”推到最右侧
        auto_row.addWidget(QLabel("保留配置"))
        auto_row.addWidget(self.save_cfg_switch)
        form.addRow("自动升级", auto_row)
        # 定制 / CID / 账号 / 密码
        form.addRow("定制", self.customize_combo)
        form.addRow("CID", self.cid_line)
        form.addRow("账号", self.user_line)
        form.addRow("密码", self.passwd_line)

        # 5) 按钮：确认升级 / 取消升级
        confirm_btn = QPushButton("确认升级")
        cancel_btn = QPushButton("取消升级")
        confirm_btn.setFixedHeight(34)
        cancel_btn.setFixedHeight(34)
        confirm_btn.clicked.connect(self.accept)
        cancel_btn.clicked.connect(self.reject)
        btns = QHBoxLayout()
        btns.addStretch(1)
        btns.addWidget(cancel_btn)
        btns.addWidget(confirm_btn)

        self.device_combo.currentIndexChanged.connect(self._on_device_changed)
        self.device_combo.editTextChanged.connect(self._on_device_edit_changed)
        self.save_cfg_switch.toggled.connect(self._on_save_config_toggled)
        self.customize_combo.currentIndexChanged.connect(self._on_customize_changed)
        # 记录用户对 设备地址/账号/密码 三个输入框的手动输入(供下次升级优先预填)
        self.device_address_line.textChanged.connect(self._track_manual_input)
        self.user_line.textChanged.connect(self._track_manual_input)
        self.passwd_line.textChanged.connect(self._track_manual_input)
        self._on_customize_changed(self.customize_combo.currentIndex())
        # 最后应用上次手动输入(优先于设备/定制自动填入)
        self._apply_remembered_inputs()

        layout = QVBoxLayout(self)
        layout.setSpacing(14)
        # 弹窗尺寸始终随内容自适应: 避免窗口过窄把左侧标签列压缩, 导致
        # “设备/自动升级/账户密码”等描述文字被省略号截断(SetFixedSize 自动按 sizeHint 调宽)
        layout.setSizeConstraint(QLayout.SetFixedSize)
        layout.addLayout(form)
        layout.addLayout(btns)

    def refresh_auto_upgrade(self):
        """每次弹窗前刷新自动升级开关: 数据取自 auto-upgrade(配置已在启动阶段加载到内存)"""
        auto = bool(self._conf.auto_upgrade) if self._conf else False
        self.auto_switch.setChecked(auto, animate=False)

    def populate_devices(self, machines):
        """按自动升级状态填充/置灰设备下拉框。

        machines: 来自 rdemp.get_own_machines()(元素为 dict, 以 machinename 作为下拉项);
                  自动升级关闭或获取失败时传空列表 -> 设备栏置灰。
        若用户此前手动输入过设备地址(会话内记忆), 会先把该地址并入下拉框并优先选中,
        而不是留空——满足“手动输入过的地址加入下拉框并优先选中该设备”。
        """
        self.device_combo.clear()
        self._devices = []
        if machines:
            for m in machines:
                label = str(m.get("machinename") or m.get("name") or "（未知名）")
                self._devices.append(m)
                self.device_combo.addItem(label, m)
            self.device_combo.setEnabled(self.auto_switch.isChecked())
        else:
            # 无占用设备: 有位手动输入过的地址时就不放占位项(直接展示该地址);
            # 否则放占位项置灰
            if not self._remembered_active:
                self.device_combo.addItem("（无占用设备）")
            # 自动升级开启时仍允许手动输入目标地址(不强制依赖已获取设备)
            self.device_combo.setEnabled(self.auto_switch.isChecked())
        # 上次手动输入过的地址: 并入下拉框并优先选中该设备
        if self._remembered_active:
            self._prioritize_manual_device(ImageReadyDialog.last_manual_address or "")
        elif machines:
            self.device_combo.setCurrentIndex(0)
        self.adjustSize()   # 设备下拉项较长时弹窗自动加宽, 保证标签不截断

    def _prioritize_manual_device(self, manual):
        """把上次手动输入的设备地址作为一条新设备并入下拉框并优先选中。

        需求: 弹窗设备下拉数据来自 rdemp 获取的占用设备数组; 若用户此前手动修改过
        设备地址(已临时缓存), 则在获取数组中新增一个元素——该元素设备名为空、
        对应地址为缓存的地址——并让设备下拉框优先选中这条手动插入的设备。
        下拉项显示该地址(设备名为空), 属地标记“手动输入”。"""
        manual = (manual or "").strip()
        if not manual or manual == "—":
            return
        self._programmatic += 1
        try:
            # 新增元素: 设备名为空(不显示名称), 地址=缓存的手动修改地址
            synthetic = {"machinename": "", "name": "", "ipv4": manual,
                         "placename": "手动输入"}
            self._devices.append(synthetic)
            self.device_combo.addItem(manual, synthetic)   # 下拉显示地址
            idx = self.device_combo.findData(synthetic)
            self.device_combo.setCurrentIndex(idx if idx >= 0 else len(self._devices) - 1)
        finally:
            self._programmatic -= 1

    def _on_auto_toggled(self, checked):
        """自动升级开关被用户切换：关闭时设备栏置灰不可选(仅视觉, 不触发网络请求)"""
        self.device_combo.setEnabled(checked)

    def _machine_field(self, m, keys):
        """从设备 dict 中按候选键取第一个非空字段值(字符串化); 取不到返回 \"\""""
        if isinstance(m, dict):
            for k in keys:
                v = m.get(k)
                if v:
                    return str(v).strip()
        return ""

    def _on_device_changed(self, index):
        """设备下拉框切换: 刷新设备地址栏(仅地址)与属地栏(来自 placename)。
        正在优先展示“上次手动输入的地址”时, 程序性变化(如 populate_devices 布局)
        不覆盖该地址; 用户实际选择设备后解除记忆锁定并按所选设备刷新。"""
        if self._remembered_active and self._programmatic:
            return
        self._remembered_active = False
        item = self.device_combo.itemData(index)
        addr = self._machine_field(item, ("ipv4", "ip", "address", "addr"))
        self.device_address_line.setText(addr or "—")
        region = self._machine_field(
            item, ("placename", "region", "area", "location", "belongs",
                   "department", "site", "area_name", "location_name"))
        self.region_line.setText(region or "—")

    def _on_device_edit_changed(self, text):
        """可编辑设备框内容变化: 输入内容命中已知设备时按设备同步地址/属地;
        未命中(手动输入的地址)则把输入内容当目标地址显示, 属地置 “—”。
        升级/保留配置时以“手动输入地址优先”的 effective_bmc_address() 为准。
        程序性变化(如展示上次地址时清空下拉框)不覆盖该地址。"""
        if self._remembered_active and self._programmatic:
            return
        self._remembered_active = False
        txt = (text or "").strip()
        for m in self._devices:
            label = str(m.get("machinename") or m.get("name") or "（未知名）")
            if label == txt:
                addr = self._machine_field(m, ("ipv4", "ip", "address", "addr"))
                self.device_address_line.setText(addr or "—")
                region = self._machine_field(
                    m, ("placename", "region", "area", "location", "belongs",
                        "department", "site", "area_name", "location_name"))
                self.region_line.setText(region or "—")
                return
        if txt and txt not in ("（等待获取占用设备）", "（无占用设备）"):
            self.device_address_line.setText(txt)
            self.region_line.setText("—")
        else:
            self.device_address_line.setText("—")
            self.region_line.setText("—")

    def _on_customize_changed(self, index):
        """定制下拉框切换: 刷新 CID 与账号/密码栏(展示选定制项的 cid/user/passwd)。
        属于程序性填入, 不计入手动输入记录。"""
        item = self.customize_combo.itemData(index)
        cid = self._machine_field(item, ("cid",))
        user = self._machine_field(item, ("user", "username", "account"))
        passwd = self._machine_field(item, ("passwd", "password"))
        self.cid_line.setText(cid or "—")
        self._programmatic += 1
        try:
            self.user_line.setText(user or "")
            self.passwd_line.setText(passwd or "")
        finally:
            self._programmatic -= 1

    def _track_manual_input(self, *_):
        """用户手动编辑 设备地址/账号/密码 输入框时, 临时记录下当前值,
        供下次镜像传输完成弹窗优先预填(见 _apply_remembered_inputs)。
        程序性 setText(如设备/定制联动)通过 _programmatic 计数屏蔽, 不计入手动记录。"""
        if self._programmatic:
            return
        addr = (self.device_address_line.text() or "").strip()
        user = (self.user_line.text() or "").strip()
        passwd = self.passwd_line.text() if self.passwd_line else ""
        # 占位符 “—” 视为无效值; 空字符串表示用户主动清空
        ImageReadyDialog.last_manual_address = addr if addr and addr != "—" else ""
        ImageReadyDialog.last_manual_user = user
        ImageReadyDialog.last_manual_passwd = passwd

    def _apply_remembered_inputs(self):
        """应用上次手动输入的 设备地址/账号/密码(优先于设备/定制自动填入),
        实现“下次版本升级优先展示上次手动输入”。仅在记录非空时覆盖。
        展示上次地址时, 让设备下拉框留空(不选中已知设备), 避免地址与设备下拉冲突。"""
        self._programmatic += 1
        try:
            if ImageReadyDialog.last_manual_address:
                self.device_address_line.setText(ImageReadyDialog.last_manual_address)
                self._remembered_active = True
                # 设备下拉框展示空白: 兼容 editable combo 清空选中项+编辑文本
                self.device_combo.setCurrentIndex(-1)
                self.device_combo.setEditText("")
            if ImageReadyDialog.last_manual_user:
                self.user_line.setText(ImageReadyDialog.last_manual_user)
            if ImageReadyDialog.last_manual_passwd is not None:
                self.passwd_line.setText(
                    ImageReadyDialog.last_manual_passwd or "")
        finally:
            self._programmatic -= 1

    def _on_save_config_toggled(self, checked):
        """滑动“保留配置”开关: 向所选设备 BMC 上报保留配置。

        POST https://{bmc_ip}/redfish/v1/UpdateService/Actions/UpdateService.SaveConfiguration
        body: 开启 {"ConfigList":["Snmp","User","Network","Ntp","Sel","AuditLog","Bios"]}
              关闭 {"ConfigList":[]};
        地址取 effective_bmc_address(设备地址/设备下拉框, 可手动输入); 账户/密码取
        _current_credentials(账户密码栏可手动输入, 回退定制项/设备 user/passwd)。
        """
        device = self.selected_device()
        ip = self.effective_bmc_address()
        if not ip:
            print("保留配置: 未获取到目标BMC地址, 跳过上报")
            return
        # 账户/密码优先取账户密码栏手动输入内容, 未输入时回退定制项/设备(user/passwd)
        user, passwd = self._current_credentials()
        dname = self._machine_field(device, ("machinename", "name")) or ("手动输入" if device is None else ip)
        cust = self.customize_combo.itemData(self.customize_combo.currentIndex())
        cname = self._machine_field(cust, ("name",)) or "—"
        try:
            rdemp.send_save_configuration(ip, user, passwd, keep=bool(checked), timeout=5)
            print("保留配置: 设备=%s 定制=%s 开关=%s 上报成功" % (
                dname, cname, "开" if checked else "关"))
        except rdemp.RdmError as e:
            payload = {"ConfigList": rdemp.SAVE_CONFIGURATION_ITEMS if checked else []}
            url = "https://%s%s" % (ip, rdemp.SAVE_CONFIGURATION_PATH)
            print("保留配置: 设备=%s 定制=%s 上报失败" % (dname, cname))
            print("  请求URL: %s" % url)
            print("  请求体: %s" % json.dumps(payload, ensure_ascii=False))
            print("  账号: %s 密码: %s" % (user, passwd))
            print("  错误: %s" % e)
            if getattr(e, "body", None):
                print("  响应体: %s" % e.body)

    def save_config_checked(self):
        """保留配置开关当前状态(确认升级时读取)"""
        return self.save_cfg_switch.isChecked()

    def selected_device(self):
        """返回设备下拉框当前选中设备信息 dict(来自 get_own_machines,
        含 machinename/ipv4/属地/账户密码等); 未选设备时返回 None"""
        if not self._devices:
            return None
        idx = self.device_combo.currentIndex()
        if 0 <= idx < len(self._devices):
            return self._devices[idx]
        return None

    def auto_upgrade_checked(self):
        """自动升级开关当前状态(确认升级时读取)"""
        return self.auto_switch.isChecked()

    def effective_bmc_address(self):
        """升级/保留配置实际使用的 BMC 地址(可手动输入, 优先):
        1) 设备地址栏手动输入/修改的地址(非占位符) → 直接用它;
        2) 否则取可编辑设备框内容(选中已知设备取 ipv4, 手动输入的直接用);
        3) 都取不到时回退到设备地址栏内容; 无法确定返回 None。"""
        manual = (self.device_address_line.text() or "").strip()
        if manual and manual != "—":
            return manual
        txt = (self.device_combo.currentText() or "").strip()
        if txt and txt not in ("（等待获取占用设备）", "（无占用设备）", "—"):
            for m in self._devices:
                label = str(m.get("machinename") or m.get("name") or "（未知名）")
                if label == txt:
                    ip = self._machine_field(m, ("ipv4", "ip", "address", "addr"))
                    return ip if ip else txt
            # 未命中已知设备: 手动输入内容即为目标地址
            return txt
        return manual if manual and manual != "—" else None

    def _current_credentials(self):
        """当前确认的账户/密码(账号栏+密码栏两个独立输入框, 可手动输入, 优先):
        1) 账号栏/密码栏手动输入的内容(非占位符) → 直接使用;
        2) 否则取“定制”下拉选中项 user/passwd;
        3) 仍取不到时回退到所选设备的账户密码字段。
        返回 (username, password)。"""
        user = (self.user_line.text() or "").strip()
        passwd = self.passwd_line.text() if self.passwd_line else ""
        if user or passwd:
            return (user, passwd)
        cust = self.customize_combo.itemData(self.customize_combo.currentIndex())
        if cust:
            user = self._machine_field(cust, ("user", "username", "account"))
            passwd = self._machine_field(cust, ("passwd", "password"))
            if user or passwd:
                return (user, passwd)
        device = self.selected_device()
        if device:
            user = self._machine_field(device, ("user", "username", "account"))
            passwd = self._machine_field(device, ("passwd", "password"))
            return (user, passwd)
        return ("", "")

    def selected_bmc_info(self):
        """当前确认的 BMC 凭据: 返回 (bmc_ip, username, password)。
        地址取 effective_bmc_address(可手动输入/选中设备 ipv4),
        账户/密码取 _current_credentials(账户密码栏可手动输入, 回退定制项/设备),
        与“保留配置”上报同源。"""
        ip = self.effective_bmc_address()
        user, passwd = self._current_credentials()
        return (ip, user, passwd)


class UpgradeCompleteDialog(QDialog):
    """升级完成弹窗：始终置顶提示。

    触发升级完成后模态弹出, 提示“升级完成，请等待BMC重启”，用户点“确定”关闭。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("升级完成")
        self.setModal(True)
        # 始终置顶 + 对话框类型: 弹窗显示在最上层, 第一时间提示升级完成
        self.setWindowFlags(self.windowFlags() | Qt.WindowStaysOnTopHint | Qt.Dialog)

        text = QLabel("升级完成，请等待BMC重启")
        text.setAlignment(Qt.AlignCenter)
        text.setFont(QFont("微软雅黑", 12))

        ok_btn = QPushButton("确定")
        ok_btn.setFixedSize(120, 34)
        ok_btn.clicked.connect(self.accept)

        layout = QVBoxLayout(self)
        layout.setSpacing(18)
        layout.setContentsMargins(28, 24, 28, 20)
        layout.addWidget(text)
        layout.addWidget(ok_btn, alignment=Qt.AlignCenter)


class UpgradeFailedDialog(QDialog):
    """升级/上传失败弹窗：始终置顶提示。

    触发固件上传或升级(刷写)失败后模态弹出, 标题“升级失败”,
    展示失败原因与 BMC 返回的响应数据(HTTP 状态/响应体), 用户点“确定”关闭。
    """

    def __init__(self, detail="", parent=None):
        super().__init__(parent)
        self.setWindowTitle("升级失败")
        self.setModal(True)
        # 始终置顶 + 对话框类型: 弹窗显示在最上层, 第一时间提示升级失败
        self.setWindowFlags(self.windowFlags() | Qt.WindowStaysOnTopHint | Qt.Dialog)

        title = QLabel("升级失败")
        title.setAlignment(Qt.AlignCenter)
        title.setFont(QFont("微软雅黑", 13))
        title.setStyleSheet("color: #e74c3c; font-weight: bold;")

        self.detail_edit = QTextEdit()
        self.detail_edit.setReadOnly(True)
        self.detail_edit.setPlainText(detail or "升级失败")
        self.detail_edit.setMinimumSize(440, 200)
        self.detail_edit.setFont(QFont("Consolas", 9))

        ok_btn = QPushButton("确定")
        ok_btn.setFixedSize(120, 34)
        ok_btn.clicked.connect(self.accept)

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(24, 20, 24, 18)
        layout.addWidget(title)
        layout.addWidget(self.detail_edit)
        layout.addWidget(ok_btn, alignment=Qt.AlignCenter)


class CvVideoWallpaperView(QWidget):
    """CPU 渲染的视频壁纸层(QWidget 纯软件渲染): 用 OpenCV 逐帧解码 + QImage 上屏。

    与 GPU 模式(VideoWallpaperView, QtMultimedia 硬件解码)完全独立的渲染组件, 不共用
    任何媒体会话/QGraphicsVideoItem。接口与 VideoWallpaperView 对齐, 主窗口通过
    _wallpaper_view 统一操作。信号: errorOccurred(str) / mediaReady()。
    """

    errorOccurred = pyqtSignal(str)   # 播放失败, 携带错误描述
    mediaReady = pyqtSignal()         # 媒体已可播放(取消主窗口“超时未出画面”看门狗)

    _FPS = 30

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAutoFillBackground(False)
        self._cv2 = None
        self._cap = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(False)
        self._timer.setInterval(max(1, int(1000.0 / self._FPS)))
        self._timer.timeout.connect(self._tick)
        self._frame = QImage()
        self._native = (0, 0)
        self._pos_frames = 0
        self._path = None
        self._loaded = False
        self._had_error = False
        self._poster = QPixmap()
        # mediaReady 延迟(单发)发出: 主窗口在 load() 返回后才 start(看门狗),
        # 若 load() 内同步 emit mediaReady 会早于看门狗启动, 导致看门狗无人解除
        # (兜底: GPU 媒体就绪本身也是异步事件)。故用单发定时器模拟异步就绪。
        self._readyTimer = QTimer(self)
        self._readyTimer.setSingleShot(True)
        self._readyTimer.setInterval(150)
        self._readyTimer.timeout.connect(self._emit_media_ready_async)

    def _emit_media_ready_async(self):
        """单发定时器触发, 在 watchDog 启动之后到达并停掉它(见 load 注释)"""
        if self._loaded and self._cap is not None:
            self.mediaReady.emit()

    # ---------------- 对外接口(与 VideoWallpaperView 对齐) ----------------
    def load(self, path):
        """加载并循环播放视频壁纸(纯 CPU 软件渲染)"""
        try:
            path = os.path.normcase(os.path.abspath(path))
        except Exception:
            pass
        self.stop()
        self._cv2 = _get_cv2()
        if self._cv2 is None:
            self.errorOccurred.emit("未安装 OpenCV, 无法使用 CPU 渲染模式播放视频")
            return
        self._path = path
        self._had_error = False
        cap = None
        try:
            cap = self._cv2.VideoCapture(path)
            if not cap.isOpened():
                cap = None
                self.errorOccurred.emit("OpenCV 无法打开该视频: %s" % path)
                return
            self._native = (int(cap.get(self._cv2.CAP_PROP_FRAME_WIDTH)),
                            int(cap.get(self._cv2.CAP_PROP_FRAME_HEIGHT)))
            self._pos_frames = 0
            self._cap = cap
            self._loaded = True
            self._tick()
            self._timer.start()
            self._readyTimer.start()   # 异步发 mediaReady, 解除主窗口“超时未出画面”看门狗
        except Exception as e:
            print("CPU渲染: 打开视频失败:", repr(e))
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
                self._cap = None
            self._loaded = False
            self.errorOccurred.emit("CPU 渲染无法播放该视频: %s" % e)

    def stop(self):
        """停止播放并释放解码器(切换静态图或窗口关闭时调用)"""
        self._timer.stop()
        self._readyTimer.stop()
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass
        self._cap = None
        self._frame = QImage()
        self._pos_frames = 0
        self._path = None
        self._loaded = False
        self._had_error = False
        self.update()

    def set_poster(self, pixmap):
        """设置首帧兜底图(QPixmap): 首帧未解码出来前用该图盖住画面层。"""
        if pixmap is not None and not pixmap.isNull():
            self._poster = QPixmap(pixmap)
        else:
            self._poster = QPixmap()
        self.update()

    def set_rendering(self, enabled):
        """CPU 渲染开关: 前台(enabled=True)恢复解码, 离开前台(False)停定时器+释放解码器,
        以降低后台 CPU/GPU 占用。暂停时保留最后一帧画面(不黑屏)。"""
        if not self._loaded or not self._path:
            return
        if enabled:
            if self._timer.isActive():
                return
            self._cv2 = _get_cv2()
            if self._cv2 is None:
                return
            try:
                cap = self._cv2.VideoCapture(self._path)
                if cap.isOpened():
                    try:
                        cap.set(self._cv2.CAP_PROP_POS_FRAMES, int(self._pos_frames))
                    except Exception:
                        pass
                    self._cap = cap
                    self._tick()
                    self._timer.start()
            except Exception as e:
                print("CPU渲染: 恢复播放失败:", repr(e))
        else:
            self._timer.stop()
            if self._cap is not None:
                try:
                    self._pos_frames = int(self._cap.get(self._cv2.CAP_PROP_POS_FRAMES))
                except Exception:
                    pass
                try:
                    self._cap.release()
                except Exception:
                    pass
            self._cap = None

    def set_known_native(self, w, h):
        """外部(OpenCV)提前给出视频原生分辨率(接口对齐; 自身已可读取, 冗余安全)"""
        if w > 0 and h > 0:
            self._native = (int(w), int(h))

    # ---------------- 内部实现 ----------------
    def _tick(self):
        """读一帧并转 QImage 上屏; 播到结尾自动回绕(循环)"""
        cap = self._cap
        cv2 = self._cv2
        if cap is None or cv2 is None or not self._loaded:
            return
        try:
            ok, frame = cap.read()
            if not ok or frame is None:
                try:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                except Exception:
                    pass
                ok, frame = cap.read()
                if not ok or frame is None:
                    if not self._had_error:
                        self._had_error = True
                        self.errorOccurred.emit("CPU 渲染解码视频失败")
                    return
            h, w = frame.shape[0], frame.shape[1]
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            self._frame = QImage(rgb.data, w, h, rgb.strides[0],
                                 QImage.Format_RGB888).copy()
            try:
                self._pos_frames = int(cap.get(cv2.CAP_PROP_POS_FRAMES))
            except Exception:
                pass
            self.update()
        except Exception as e:
            print("CPU渲染: 读取帧失败:", repr(e))

    # ---------------- 绘制 ----------------
    def paintEvent(self, event):
        """把当前帧按 cover 铺满居中绘制(不变形, 中心裁剪)"""
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            vw, vh = self.width(), self.height()
            if vw <= 0 or vh <= 0:
                return
            if not self._frame.isNull():
                img = self._frame
                iw, ih = img.width(), img.height()
                if iw > 0 and ih > 0:
                    scale = max(vw / float(iw), vh / float(ih))
                    dw, dh = int(iw * scale), int(ih * scale)
                    dx = (vw - dw) // 2
                    dy = (vh - dh) // 2
                    painter.drawImage(QRect(dx, dy, dw, dh), img,
                                      QRect(0, 0, iw, ih))
                    return
            poster = getattr(self, "_poster", QPixmap())
            if not poster.isNull():
                p = poster
                pw, ph = p.width(), p.height()
                if pw > 0 and ph > 0:
                    scale = max(vw / float(pw), vh / float(ph))
                    dw, dh = int(pw * scale), int(ph * scale)
                    dx = (vw - dw) // 2
                    dy = (vh - dh) // 2
                    painter.drawPixmap(dx, dy, dw, dh, p)
        finally:
            painter.end()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update()


class VideoWallpaperView(QGraphicsView):
    """视频壁纸渲染层：用 QtMultimedia 的 QMediaPlayer + QGraphicsVideoItem 直接渲染 mp4，
    代替 OpenCV 后台线程逐帧解码。解码/缩放/渲染全部交给系统多媒体后端
    (Windows 上强制为 Media Foundation, 见 _force_media_foundation, 通常走硬件加速),
    主进程几乎不额外占用 CPU。

    - 画面按窗口等比 cover 铺满居中(不变形、溢出裁剪)，随窗口尺寸自动跟随；
    - 循环播放: 距结尾 ~120ms 时"提前回跳"归零继续播, 不踩 EndOfMedia,
      表面不清空, 循环无蓝屏/闪黑；
    - 整层背景透明且不拦截任何鼠标/键盘事件(事件穿透到下层按钮/心跳球/窗口)；
    - Windows 上启动时会停用 DirectShow 后端、强制走 Media Foundation(见
      _force_media_foundation), 这样无需安装第三方解码器也能播 H.264；
    - 打开/解码失败时发 errorOccurred 交由主窗口提示。
    """

    errorOccurred = pyqtSignal(str)   # 播放失败，携带错误描述
    mediaReady = pyqtSignal()         # 媒体已可播放(取消主窗口“超时未出画面”看门狗)

    # 提前回跳的核心前提是回跳点采样足够密: Qt5 QMediaPlayer 的 positionChanged 默认每秒只发 1 次
    # (notifyInterval=1000ms), 而回跳窗口本身只有 ~120ms。每秒 1 次的回调大概率落在窗口外,
    # 视频会真的播到 EndOfMedia 走兜底重启(表面清空 → 每次循环都卡一下/闪一下)。因此在 __init__
    # 里把 notifyInterval 调到 50ms, 让回跳点能被精确锁定在同一条媒体会话里连续播放, 几乎永不踩 EndOfMedia。
    _POSITION_NOTIFY_MS = 50   # positionChanged 通知间隔(毫秒): 回跳点采样粒度
    _LOOP_AHEAD_MS = 120       # 距结尾剩余毫秒 → 触发提前回跳(50ms 采样下仍有 ≥70ms 解码/呈现余量, 不踩 EndOfMedia)
    _LOOP_MIN_PERIOD_MS = 500  # 视频时长小于该值不做预判(太短), 交给 EndOfMedia 兜底
    _LOOP_COOLDOWN_MS = 200    # 两次回跳最短间隔(毫秒): 防 seek 生效前残留的近尾 positionChanged 重复回跳
    # cover 过扫描像素(每边): 让视频矩形严格比窗口各大几像素再居中, 消除两种情况导致的“左/上缝隙”:
    #   ①窗口与视频宽高比接近时, cover 矩形某边会几乎精确贴住窗口边缘, 硬件视频表面(D3D/DXVA)
    #     的子像素纹理对齐误差会让那 1px 露出下层底色 —— 多溢出几像素后该缝被裁剪到窗口外;
    #   ②场景尺寸与视频矩形不一致时(QGraphicsView 自动 sceneRect/居中滚动错位), 视频矩形会
    #     整体偏移、盖不满左/上边缘 —— _apply_cover 先把场景钉死在窗口大小, 不滚动不居中错位。
    _COVER_OVERSCAN_PX = 2

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.NoFocus)
        # 壁纸层垫底: 永远不拦截输入, 鼠标/键盘事件穿透到下层控件
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.viewport().setAttribute(Qt.WA_TransparentForMouseEvents, True)
        # 背景透明: 主窗口 paintEvent 绘制的蓝色底/静态图能透出来
        self.setStyleSheet("QGraphicsView { border: none; background: transparent; }")
        self.setAutoFillBackground(False)
        self.viewport().setAutoFillBackground(False)
        self.setBackgroundBrush(Qt.transparent)   # 场景背景透明(透出下层蓝色/静态图)

        # 媒体播放器 + 手动无缝循环(壁纸不发声: 静音, 顺带避免依赖音频渲染器)。
        # 注意: 不用 QMediaPlaylist.Loop 做循环——该模式下每次播到结尾 Qt 都会重新
        # loadMedia 重建一次 Media Foundation 会话(EVR 渲染器/D3D 表面)再播放;
        # 壁纸 24x7 常驻, 频繁的会话拆建与硬件解码器并发会踩中显卡驱动竞态,
        # 引发蓝屏(GPU TDR: nvlddmkm/dxgmms1/igfx 等)。也不"播到底再 setPosition(0)"
        # 式循环——媒体结束(EndOfMedia)那一刻后端已停帧、表面被清空, 回跳前的空窗
        # 会透出底层蓝色底(短蓝屏), 重新 play 到首帧又偶尔闪黑。
        # 这里改为"提前回跳": 跟踪 position, 距结尾还剩 ~120ms 时在播放中原地
        # setPosition(0), 全程不踩 EndOfMedia: 表面不清空、不复用会话、旧帧保持到
        # 新帧就绪, 循环几乎无感(EndOfMedia 仅作超短视频的兜底路径)。
        self._player = QMediaPlayer(self)
        self._player.setMuted(True)
        # 关键: 把 positionChanged 通知间隔从默认 1000ms 降到 50ms。否则每秒只采到 1 次位置,
        # 结尾前 ~120ms 的“提前回跳”窗口大概率被跳过, 视频会真的播到 EndOfMedia 走兜底重启
        # (表面清空 → 每次循环都闪一下/卡一下)。密采样后每次循环都能精确提前回跳, 全程保持
        # PlayingState、复用同一媒体会话, 表面不清空, 循环无感。
        try:
            self._player.setNotifyInterval(max(20, int(getattr(self, "_POSITION_NOTIFY_MS", 50))))
        except Exception as e:
            print("视频壁纸: 设置位置通知间隔失败(不影响播放):", repr(e))
        self._player.positionChanged.connect(self._on_position_changed)
        self._loop_timer = QTimer(self)              # EndOfMedia 兜底防抖: 合并重复信号
        self._loop_timer.setSingleShot(True)
        self._loop_timer.setInterval(0)
        self._loop_timer.timeout.connect(self._restart_loop)
        self._restart_tries = 0                      # 连续回跳失败计数(防空转烧 GPU)
        self._loop_clock = QElapsedTimer()           # 提前回跳节流(防重复触发)
        self._loop_clock.start()
        self._last_loop_ms = -1000000                # 初始置为极早时刻, 首次回跳不受限

        # 场景 + 视频渲染项
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self._video_item = QGraphicsVideoItem()
        # 画面永远铺满: item 尺寸由 _apply_cover 按视频原生分辨率算好 cover 矩形再设置,
        # 因此不会变形; 用 IgnoreAspectRatio 能避免 nativeSize 未知阶段被 letterbox
        # (黑边) —— 12x9 的窗口放 16:9 视频也不会“没铺满”。
        self._video_item.setAspectRatioMode(Qt.IgnoreAspectRatio)
        self._scene.addItem(self._video_item)
        try:
            self._player.setVideoOutput(self._video_item)   # 绑定输出目标
        except Exception as e:
            print("视频壁纸: setVideoOutput 失败:", repr(e))

        self._media_path = None
        self._had_error = False
        self._loaded = False        # 是否已加载媒体(未加载前不信任 nativeSize 默认值)
        self._known_native = (0, 0) # 最近一次已知的视频原生分辨率(nativeSize 未就绪时 cover 依据)

        self._player.error.connect(self._on_player_error)
        self._player.mediaStatusChanged.connect(self._on_media_status)
        self._video_item.nativeSizeChanged.connect(self._on_native_size)
        # 防闪遮罩层: 置于视频画面之上的不透明 QGraphicsPixmapItem。视频还没有可显示画面时
        # (启动首帧未就绪 / 循环回跳瞬间), 用首帧或当前帧盖住整个画面层, 不透出主窗口的
        # 蓝色底, 也不让 Media Foundation seek 间隙的黑色闪帧露出来 —— 消除"启动蓝屏"与
        # "循环闪一下"。z 值高于视频渲染项, 正常播放时隐藏, 始终在视图内部不入列表。
        self._mask_item = QGraphicsPixmapItem()
        self._mask_item.setZValue(50)
        self._mask_item.setVisible(False)
        self._scene.addItem(self._mask_item)
        self._poster_pixmap = QPixmap()      # 兜底首帧(OpenCV 提取), 供循环抓帧失败时回退
        self._loop_pending_hide = False      # 循环回跳后等待"新帧已呈现"再收遮罩
        self._loop_reset_seen = False        # 循环回跳后是否已看到位置真的复位到片头(seek 生效)
        self._mask_is_grab = False           # 当前遮罩是否为"整窗抓帧"(是 → 不再 cover 二次缩放, 避免循环瞬间画面轻微放大)
        # 两个独立单发定时器: 一个负责启动后收起首帧兜底, 一个负责循环回跳后收起过渡帧,
        # 防止相互覆盖导致遮罩收得过早(又露出蓝/黑缝)。
        self._poster_timer = QTimer(self)
        self._poster_timer.setSingleShot(True)
        self._poster_timer.setInterval(160)
        self._poster_timer.timeout.connect(self._hide_mask)
        self._mask_timer = QTimer(self)
        self._mask_timer.setSingleShot(True)
        self._mask_timer.setInterval(260)    # 循环回跳兜底收起时间: 留足慢速解码器出首帧的余量
        self._mask_timer.timeout.connect(self._hide_mask)
        self._apply_cover()         # 顶层还没 show 前先把画面铺满全窗

    # ---------------- 对外接口 ----------------
    def load(self, path):
        """加载并循环播放视频壁纸(path 为本地文件绝对路径)"""
        path = os.path.normcase(os.path.abspath(path))
        # 同一壁纸已在播放: 直接返回, 避免重建媒体会话(重建会引入蓝屏竞态)
        if (self._loaded and self._media_path == path
                and self._player.state() == QMediaPlayer.PlayingState):
            return
        self._media_path = path
        self._had_error = False
        self._known_native = (0, 0)   # 换了视频, 重新等 nativeSizeChanged
        try:
            self._player.setMedia(QMediaContent(QUrl.fromLocalFile(path)))
            self._loaded = True
            self._apply_cover()          # 画面未知先铺满, nativeSizeChanged 后再精确 cover
            self._player.play()
        except Exception as e:
            print("视频壁纸: load 失败:", repr(e))
            self.errorOccurred.emit("加载视频失败: %s" % e)

    def stop(self):
        """停止播放并清空媒体(切换到静态图或窗口关闭时调用)"""
        try:
            self._loop_timer.stop()
        except Exception:
            pass
        self._restart_tries = 0
        # 停止/切换壁纸时同时收起防闪遮罩并丢弃兜底帧
        try:
            self._hide_mask()
            self._poster_pixmap = QPixmap()
        except Exception:
            pass
        try:
            self._player.stop()
        except Exception:
            pass
        try:
            # 清空媒体并释放后端会话/渲染器资源(不再依赖 playlist.clear)
            self._player.setMedia(QMediaContent())
        except Exception:
            pass
        self._media_path = None
        self._had_error = False
        self._loaded = False
        self._known_native = (0, 0)

    def player(self):
        """暴露播放器(供主窗口查询状态/媒体时长等)"""
        return self._player

    def set_rendering(self, enabled):
        """前台渲染开关: 软件窗口在前台(最上层)时播放, 离开前台/被遮挡时暂停,
        以降低 CPU/GPU 占用。只暂停/继续播放, 不重建媒体会话(重建会引入蓝屏竞态),
        也不释放后端资源 —— 回到前台后原位置继续播。暂停时保留当前帧(不黑屏)。"""
        if not self._loaded or not self._media_path:
            return
        try:
            if enabled:
                if self._player.state() != QMediaPlayer.PlayingState:
                    self._player.play()
            else:
                # 仅暂停: 停掉 EndOfMedia 兜底定时器, 媒体会话/位置/画面帧都保留
                try:
                    self._loop_timer.stop()
                except Exception:
                    pass
                if self._player.state() != QMediaPlayer.PausedState:
                    self._player.pause()
        except Exception as e:
            print("视频壁纸: 切换渲染状态失败:", repr(e))

    # ---------------- 防闪遮罩(启动兜底帧 / 循环回跳过渡帧) ----------------
    def set_poster(self, pixmap):
        """设置视频壁纸的首帧兜底图(pixmap 为 QPixmap): 播放未就绪/解码失败时用该帧盖住
        画面层, 不再透出主窗口的蓝色底色; 播放真正开始(mediaReady)后由 _poster_timer 自动收起。"""
        self._poster_pixmap = pixmap if pixmap is not None else QPixmap()
        if self._poster_pixmap.isNull():
            self._hide_mask()
            return
        self._show_mask(self._poster_pixmap)

    def _grab_current_frame(self):
        """抓取视图当前画面作为循环回跳的过渡兜底帧; 失败/空白回退到首帧兜底图。

        返回 (pixmap, is_viewport_grab):
        - is_viewport_grab=True 表示抓到的是"整窗画面"(尺寸与窗口一致, 内容就是此刻屏幕上的
          那一帧) —— 展示时不再做任何 cover/过扫描二次缩放。若仍按 _refit_mask 的 cover 逻辑
          把已铺满窗口的画面再放大一点(约 cover+overscan 那一档), 循环瞬间画面会"轻微放大",
          收起遮罩再跳回来, 就成了每次循环一个"放大-还原"的抖动。
        - False 表示回退到了 OpenCV 首帧兜底图(后者是视频原生分辨率, 需按 cover 铺满)。

        由于硬件解码(DXVA/D3D overlay)的视频面不一定被 grab 捕获, 抓到的可能是纯黑图
        —— 用 _pixmap_is_blank 先做全黑检测, 抓到黑图就丢弃, 改用 OpenCV 首帧兜底图。
        循环回跳是回到片头, 首帧恰好就是新一轮要显示的第一帧, 用它做遮罩视觉无缝且绝不黑。
        """
        try:
            pix = self.viewport().grab()
            if pix.isNull():
                pix = self.grab()
            if not pix.isNull() and not _pixmap_is_blank(pix):
                return pix, True
        except Exception as e:
            print("视频壁纸: 抓取当前帧失败:", repr(e))
        poster = self._poster_pixmap if not self._poster_pixmap.isNull() else QPixmap()
        return poster, False

    def _show_mask(self, pixmap, is_grab=False, sync=False):
        """显示防闪遮罩(启动首帧兜底 / 循环回跳过渡帧)。

        - is_grab: 该帧是否为"整窗抓帧"(循环回跳用)。是 → _refit_mask 原样铺满窗口,
          不再 cover 二次缩放, 消除循环瞬间的"轻微放大"。
        - sync: 是否强制同步上屏(self.viewport().repaint())。循环回跳必须传 True ——
          update() 只是调度稍后重绘, 若遮罩还没真正画上去就 setPosition(0), Media Foundation
          seek 间隙会把画面清成黑/空帧, 露出"闪一下"。同步重绘保证遮罩先于 seek 真正显示。
        """
        if pixmap is None or pixmap.isNull():
            return
        self._mask_is_grab = bool(is_grab)
        self._mask_item.setPixmap(pixmap)
        # 必须先显示再缩放: _refit_mask 依赖 isVisible() 才执行 cover 计算。
        # 若在 setVisible(True) 之前调用, 首次展示/每次循环回跳时(上一次已隐藏)
        # _refit_mask 都会早退, 遮罩会以原始尺寸(原生分辨率/设备像素)直贴 (0,0) 显示,
        # 比窗口大 → 循环瞬间画面"突然放大"。先置可见再 refit 才能按窗口等比 cover 铺满居中。
        self._mask_item.setVisible(True)
        self._refit_mask()
        self._mask_item.update()
        self.update()                       # 先调度重绘(不阻塞), sync 时再强制真正上屏
        if sync:
            try:
                self.viewport().repaint()   # 循环回跳: 确保遮罩已上屏, 再让后端去 seek
            except Exception:
                try:
                    self.repaint()
                except Exception:
                    pass

    def _hide_mask(self):
        try:
            self._poster_timer.stop()
        except Exception:
            pass
        try:
            self._mask_timer.stop()
        except Exception:
            pass
        self._loop_pending_hide = False
        if self._mask_item.isVisible():
            self._mask_item.setVisible(False)
            self.update()

    def _refit_mask(self):
        """遮罩图按视图铺满/铺满居中, 窗口变尺寸时自动跟随。

        - "整窗抓帧"(循环回跳过渡帧): 它就是此刻屏幕上的那一帧, 画面与视频完全一致,
          原样缩放到窗口尺寸贴 (0,0)(高分屏抓帧是物理 2x 像素, 缩放回落。等比, 不畸变)。
          不再做 cover/过扫描二次缩放 —— 否则把已铺满的画面再放大一档, 循环瞬间"轻微放大"。
        - "首帧兜底图"(视频原生分辨率): 按 cover 铺满居中(与视频画面同裁切, 不留黑边)。
          与 _apply_cover 相同: 每边多溢出 _COVER_OVERSCAN_PX, 兜底首帧也不会在左/上边缘
          精确贴边而透出 1px 底色(播放未就绪阶段同样不留缝)。"""
        if self._mask_item is None or not self._mask_item.isVisible():
            return
        pix = self._mask_item.pixmap()
        if pix.isNull():
            return
        vw, vh = max(int(self.width()), 1), max(int(self.height()), 1)
        if getattr(self, "_mask_is_grab", False):
            # 整窗抓帧: 原样缩放到窗口逻辑尺寸后贴 (0,0), 内容与 seek 前画面逐像素一致,
            # 循环瞬间既不放大、也不留缝、也不移位。
            filled = pix.scaled(vw, vh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            # scaled() 会继承源图的 devicePixelRatio(高分屏抓帧是 2x): 若不清掉, 场景里按
            # 1/DPR 显示, 遮罩只贴住左上四分之一, 盖不满窗口。显式复位为 1, 令其精确占满窗口。
            filled.setDevicePixelRatio(1.0)
            self._mask_item.setPixmap(filled)
            self._mask_item.setOffset(QPointF(0.0, 0.0))
            return
        ov = int(max(0, getattr(self, "_COVER_OVERSCAN_PX", 0)))
        tw, th = vw + 2 * ov, vh + 2 * ov
        scaled = pix.scaled(tw, th, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        scaled.setDevicePixelRatio(1.0)
        self._mask_item.setPixmap(scaled)
        self._mask_item.setOffset(QPointF((vw - scaled.width()) / 2.0,
                                          (vh - scaled.height()) / 2.0))

    # ---------------- 内部实现 ----------------
    def _apply_cover(self, *args):
        """把视频画面按窗口尺寸等比 cover 铺满居中(不变形, 溢出裁剪, 永不 letterbox)。

        关键: QGraphicsVideoItem 已用 IgnoreAspectRatio, item 尺寸在此精确设为与视频
        原生分辨率同宽高比的 cover 矩形 —— 画面恰好铺满窗口, 无黑边。同时:
        - 把场景钉死在窗口大小(sceneRect == 窗口), 关闭自动滚动/居中, 视频矩形不会再被
          QGraphicsView 的自动 sceneRect 顶/挤到一边(那是“左/上出现一条缝”的根源之一);
        - 视频矩形每边额外过扫描 _COVER_OVERSCAN_PX 像素(等比放大, 不变形), 严格比窗口大,
          边不再与窗口精确贴合, 硬件视频纹理子像素错位造成的左/上 1px 缝被裁到窗口外。
        原生分辨率未就绪时用最近一次已知值; 都无则先铺满全窗, nativeSizeChanged 后再精确 cover。
        """
        self._refit_mask()   # 遮罩图跟随窗口尺寸同步 cover
        vw, vh = max(int(self.width()), 1), max(int(self.height()), 1)
        ov = float(max(0, getattr(self, "_COVER_OVERSCAN_PX", 0)))
        # 钉死场景视口 = 窗口: 视图既不滚动也无居中错位, 可见区域恒为 (0,0,w,h)
        try:
            self.setSceneRect(QRectF(0, 0, vw, vh))
        except Exception:
            pass
        nw = nh = 0
        if getattr(self, "_loaded", False):
            ns = self._video_item.nativeSize()
            nw, nh = int(ns.width()), int(ns.height())
        if nw <= 0 or nh <= 0:
            nw, nh = getattr(self, "_known_native", (0, 0))
        if nw > 0 and nh > 0:
            # 向四周各多溢出 ov 像素的 cover: 画面恒严格大于窗口, 左/上边缘永不留缝
            scale = max((vw + 2 * ov) / float(nw), (vh + 2 * ov) / float(nh))
            iw, ih = nw * scale, nh * scale
            self._video_item.setSize(QSizeF(iw, ih))
            self._video_item.setOffset(QPointF((vw - iw) / 2.0, (vh - ih) / 2.0))
        else:
            # 原生分辨率未知: 先按窗口铺满并四周各多溢出 ov 像素(同样防精确贴边留缝)
            self._video_item.setSize(QSizeF(vw + 2 * ov, vh + 2 * ov))
            self._video_item.setOffset(QPointF(-ov, -ov))

    def set_known_native(self, w, h):
        """外部(OpenCV)提前给出视频原生分辨率: 解码/后端尺寸尚未就绪前也立刻按 cover 铺满。
        之后 nativeSizeChanged 到达后仍会以播放器实际尺寸为准再校准一次。"""
        if w > 0 and h > 0:
            self._known_native = (int(w), int(h))
            self._apply_cover()

    def _on_native_size(self, *args):
        """视频原生分辨率就绪: 记住它, 再按 cover 精确铺满(任何分辨率都不留黑边)。"""
        ns = self._video_item.nativeSize()
        nw, nh = int(ns.width()), int(ns.height())
        if nw > 0 and nh > 0:
            self._known_native = (nw, nh)
        self._apply_cover()

    def _on_position_changed(self, pos):
        """提前回跳: 不在 EndOfMedia(届时表面已清空, 回跳前会闪蓝/黑)时才归零,
        而是距结尾还剩 _LOOP_AHEAD_MS 时就原地 setPosition(0) 继续播。
        回跳全程保持 PlayingState、复用同一媒体会话, 渲染表面不清空,
        旧帧会一直保持到新(开头)帧就绪, 循环几乎察觉不到切换。
        """
        if not self._loaded:
            return                                     # 已 stop/换壁纸, 不再处理
        # 循环回跳后收起过渡遮罩, 须同时满足两个条件, 避免过早收起露出发黑的 seek 间隙:
        #   ①位置真的复位到了片头(seek 已生效) —— 排除 setPosition 前残留的近尾 positionChanged;
        #   ②复位后新位置又推进到了安全阈值(120ms: 给慢速解码器足够时间把"开头新帧"真正
        #     呈现上屏) —— 此刻新首帧通常已被后端呈现上屏。
        # 都没满足就继续遮着(由 _mask_timer 兜底收起), 宁可多遮也不在 seek 间隙透出黑/空帧。
        if self._loop_pending_hide:
            if not self._loop_reset_seen:
                if pos < 30:
                    self._loop_reset_seen = True
            elif pos > 120:
                self._loop_pending_hide = False
                self._hide_mask()
        if self._player.state() != QMediaPlayer.PlayingState:
            return
        try:
            dur = self._player.duration()
        except Exception:
            return
        if pos < 0 or dur < self._LOOP_MIN_PERIOD_MS or pos < dur - self._LOOP_AHEAD_MS:
            return        # 时长未知/视频太短, 或尚未临近结尾: 交给 EndOfMedia 兜底
        now = self._loop_clock.elapsed()
        if now - self._last_loop_ms < self._LOOP_COOLDOWN_MS:
            return        # 防抖: seek 生效前可能残留近尾的 positionChanged, 避免重复回跳
        self._last_loop_ms = now
        self._restart_tries = 0                        # 正常回跳一次, 清零失败计数
        # 回跳前先抓取当前(近结尾)帧盖在画面上(抓不到/抓到黑图时自动回退到首帧兜底图):
        # 即使 Media Foundation 在 seek 瞬间透出黑/空帧, 也被这层"过渡帧"遮住, 循环不再闪一下。
        # seek 到 0 后由新帧(上方 positionChanged 判断)或兜底定时器收起遮罩。
        self._loop_pending_hide = True
        self._loop_reset_seen = False
        # 先同步把遮罩真正画上屏再 seek: 遮罩是"整窗抓帧"(不加 cover 放大), 且 repaint
        # 确保它先于 seek 间隙显示 —— 循环不再"闪一下", 也不会"轻微放大"。
        frame, is_grab = self._grab_current_frame()
        self._show_mask(frame, is_grab=is_grab, sync=True)
        try:
            self._mask_timer.start()
            self._player.setPosition(0)                # 只 seek 不回零重建; 过渡帧保持视觉连续
            if self._player.state() != QMediaPlayer.PlayingState:
                self._player.play()
        except Exception as e:
            print("视频壁纸: 提前回跳失败:", repr(e))

    def _on_media_status(self, status):
        """媒体已缓冲/加载 → 通知主窗口可播放(取消看门狗); EndOfMedia 仅作兜底: 正常情况下
        由 _on_position_changed 提前回跳, 只有超短视频/seek 落空时才会走到这里, 尽快重启。"""
        if status in (QMediaPlayer.BufferedMedia, QMediaPlayer.LoadedMedia):
            self._restart_tries = 0
            self.mediaReady.emit()
            if not self._loop_pending_hide:
                # 首帧就绪: 稍后再收起"首帧兜底层"(给后端多留几十毫秒出首帧, 避免收得太早透出蓝/黑底)
                try:
                    self._poster_timer.start()
                except Exception:
                    pass
        elif status == QMediaPlayer.EndOfMedia:
            # 兜底回跳: 用单次计时器合并可能重复触发的 EndOfMedia, 避免双播放/争用;
            # 回跳全程不重建媒体会话。正常播放已由提前回跳拦下, 这里几乎不会命中。
            try:
                self._loop_timer.start()
            except Exception:
                self._restart_loop()

    def _restart_loop(self):
        """EndOfMedia 兜底路径: 原位回到开头继续播放(QMediaPlaylist.Loop 的替代实现)。

        正常循环由 _on_position_changed 提前回跳完成, 这里只在视频太短或 seek 落空
        (后端仍播到了 EndOfMedia)时应急重启。关键点: 不 setMedia 不重建会话,
        仅 setPosition(0)+play 复用当前媒体会话, 不给显卡驱动 TDR/蓝屏留下竞态窗口。
        """
        if not self._loaded:
            return                                     # 已 stop/换壁纸, 不再回跳
        if self._player.state() == QMediaPlayer.PlayingState:
            return                                     # 正在播放, 无需重复 play
        self._restart_tries += 1
        if self._restart_tries > 5:
            # 连续回跳失败: 停止重试, 交回主窗口提示, 避免空转烧 GPU
            print("视频壁纸: 循环回跳连续失败, 停止重试")
            try:
                self._player.stop()
            except Exception:
                pass
            return
        # EndOfMedia 兜底重启(正常情况下提前回跳已拦下): 同样先盖一层过渡帧再复位,
        # 不给回跳瞬间露出黑/蓝缝的机会。
        self._loop_pending_hide = True
        self._loop_reset_seen = False
        frame, is_grab = self._grab_current_frame()
        self._show_mask(frame, is_grab=is_grab, sync=True)
        try:
            self._mask_timer.start()
            self._player.setPosition(0)
            self._player.play()
        except Exception as e:
            print("视频壁纸: 循环回跳失败:", repr(e))

    def _on_player_error(self):
        """系统媒体后端解码失败(格式不支持/文件损坏/缺解码器)"""
        e = self._player.error()
        if e == QMediaPlayer.NoError or self._had_error:
            return
        self._had_error = True
        msg = self._player.errorString()
        if not msg:
            msg = "QtMultimedia 无法播放该视频(编码可能不受系统支持)"
        self.errorOccurred.emit(msg)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_cover()


class WallpaperTile(QFrame):
    """壁纸预览小框：单击选中并在右下角打绿色对勾(即应用为当前壁纸)，双击打开放大预览；
    右上角红色 × = 删除该壁纸(点击弹确认框)。index=0 表示“新增”框(空白 + 居中“＋”，
    点击打开文件管理器选图新增壁纸)。"""

    selectedChanged = pyqtSignal(int)   # 单击: 携带壁纸排序索引(0=点了新增框)
    previewRequested = pyqtSignal(int)  # 双击: 请求放大预览该索引壁纸
    deleteRequested = pyqtSignal(int)   # 点击右上角红色 ×: 请求删除该索引壁纸

    def __init__(self, path=None, index=0, selected=False, parent=None):
        super().__init__(parent)
        self.path = path
        self.index = index
        self._selected = selected
        self._norm = os.path.normcase(os.path.abspath(path)) if path else None
        self._pix = self._load_thumb(path)
        self._single_timer = None
        self.setFixedSize(160, 100)
        self.setCursor(Qt.PointingHandCursor)
        if index:
            if _is_video_file(path):
                self.setToolTip("单击: 选中并设置视频壁纸\n双击: 用系统播放器预览\n右上角×: 删除该壁纸")
            else:
                self.setToolTip("单击: 选中并设置壁纸\n双击: 放大预览\n右上角×: 删除该壁纸")
        else:
            self.setToolTip("点击: 选择图片/视频新增壁纸")
        # 订阅后台缩略图预载: 打开弹窗时若某张壁纸尚未解码完, 显示占位图并随后台完成即时刷新。
        # 用弱引用闭包作槽, 弹窗关闭后格子可正常回收, 不会因信号持有引用而泄漏。
        if index and path:
            manager = _ThumbManager.instance()
            ref = weakref.ref(self)
            def _thumb_slot(norm_path, pix):
                tile = ref()
                if tile is None or tile._norm is None or tile._norm != norm_path:
                    return
                if not pix.isNull() and (tile._pix.isNull() or tile._pix.cacheKey() != pix.cacheKey()):
                    tile._pix = pix
                    tile.update()
            self._thumb_slot = _thumb_slot
            manager.thumbReady.connect(self._thumb_slot, Qt.QueuedConnection)

    def _load_thumb(self, path):
        """取壁纸缩略图(带缓存 + 小图解码): 图片低分辨率解码, 视频取第一帧。
        同一壁纸一次会话内只解码一次, 重开/切换/增删后刷新不再重复卡顿。"""
        return _cached_thumb(path)

    def _is_video(self):
        return _is_video_file(self.path)

    def select(self, s):
        if self._selected != s:
            self._selected = s
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = self.rect().adjusted(1, 1, -1, -1)
        # 底色(空白/新增框/加载失败兜底)
        painter.setBrush(QColor("#3f7c9f"))
        if self._selected:
            painter.setPen(QPen(QColor("#00e676"), 3))
        else:
            painter.setPen(QPen(QColor("#5b8fb3"), 1))
        painter.drawRoundedRect(rect, 10, 10)

        if self.index == 0:
            # 新增框: 空白 + 居中大“＋”
            painter.setPen(QPen(QColor("#e8f4ff"), 5))
            cx, cy = rect.center().x(), rect.center().y()
            painter.drawLine(cx - 15, cy, cx + 15, cy)
            painter.drawLine(cx, cy - 15, cx, cy + 15)
        elif not self._pix.isNull():
            # 预览缩略图: 图片原图 / 视频首帧(等比铺满, 溢出居中裁剪)
            scaled = self._pix.scaled(rect.size(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
            px = rect.x() + (rect.width() - scaled.width()) // 2
            py = rect.y() + (rect.height() - scaled.height()) // 2
            painter.drawPixmap(px, py, scaled)
        elif self._is_video():
            # 视频但首帧不可用(未装 OpenCV/解码失败): 深色底 + 播放三角 + 底部"视频"字样
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#12222f"))
            painter.drawRect(rect)
            painter.setBrush(QColor("#2a4a5f"))
            painter.drawRoundedRect(QRectF(rect.x() + 12, rect.y() + 14,
                                           rect.width() - 24, rect.height() - 28), 8, 8)
            cx, cy = rect.center().x(), rect.center().y()
            painter.setBrush(QColor("#e8f4ff"))
            painter.drawEllipse(cx - 18, cy - 18, 36, 36)
            painter.setBrush(QColor("#12222f"))
            painter.drawPolygon(QPolygonF([QPointF(cx - 8, cy - 13),
                                           QPointF(cx + 12, cy),
                                           QPointF(cx - 8, cy + 13)]))
            painter.setPen(QColor("#bfe0ff"))
            painter.setFont(QFont(painter.font().family(), 9))
            painter.drawText(QRectF(rect), Qt.AlignHCenter | Qt.AlignBottom, "视频")

        if self.index != 0:
            # 左上角小角标区分壁纸类型: 「视频」/「图片」(mp4 与静态图分开标识)
            is_video = self._is_video()
            tag = "视频" if is_video else "图片"
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#33475b") if is_video else QColor("#1b7f4d"))
            painter.drawRoundedRect(QRectF(rect.x() + 1, rect.y() + 1, 46, 18), 9, 9)
            painter.setPen(QColor("#ffffff"))
            painter.setFont(QFont(painter.font().family(), 9))
            painter.drawText(QRectF(rect.x() + 1, rect.y() + 1, 46, 18),
                             Qt.AlignCenter, tag)

        if self._selected:
            # 右下角绿色对勾(绿圆 + 白色对勾)
            r = 14
            bx, by = rect.right() - r - 4, rect.bottom() - r - 4
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#00c853"))
            painter.drawEllipse(bx - r, by - r, 2 * r, 2 * r)
            painter.setPen(QPen(QColor("#ffffff"), 3))
            painter.drawLine(bx - 8, by, bx - 3, by + 5)
            painter.drawLine(bx - 3, by + 5, bx + 8, by - 7)

        if self.index != 0:
            # 右上角红色 ×：半透明红圆底 + 白色×, 点击删除壁纸
            dx, dy = rect.right() - 13, rect.y() + 13
            r = 11
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(221, 70, 70, 210))
            painter.drawEllipse(dx - r, dy - r, 2 * r, 2 * r)
            painter.setPen(QPen(QColor("#ffffff"), 3, Qt.SolidLine, Qt.RoundCap))
            painter.drawLine(dx - 5, dy - 5, dx + 5, dy + 5)
            painter.drawLine(dx + 5, dy - 5, dx - 5, dy + 5)
        painter.end()

    def _delete_area(self):
        """右上角红色 × 的可点击区域(仅非新增框有效)"""
        r = self.rect().adjusted(1, 1, -1, -1)
        bx, by = r.right() - 13, r.y() + 13
        return QRectF(bx - 16, by - 16, 32, 32)

    def mousePressEvent(self, event):
        # 点击右上角 × → 只请求删除, 不触发选中/新增
        if self.index != 0 and self._delete_area().contains(QPointF(event.pos())):
            self.deleteRequested.emit(self.index)
            return
        # 单击延迟触发，与双击区分: 双击只放大预览, 不改变选中
        if self.index == 0:
            self.selectedChanged.emit(0)   # 新增框 → 打开文件管理器
        else:
            if self._single_timer is not None:
                self._single_timer.stop()
            self._single_timer = QTimer(self)
            self._single_timer.setSingleShot(True)
            self._single_timer.setInterval(QApplication.doubleClickInterval() + 20)
            self._single_timer.timeout.connect(lambda: self.selectedChanged.emit(self.index))
            self._single_timer.start()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if self._single_timer is not None:
            self._single_timer.stop()
            self._single_timer = None
        if self.index != 0:
            self.previewRequested.emit(self.index)
        super().mouseDoubleClickEvent(event)


class WallpaperDialog(QDialog):
    """个性化弹窗：第一节=壁纸预览。
    - 第一格为空白“＋”新增框: 打开文件管理器选图 → 以原始文件名拷贝到壁纸目录(不再改名);
    - 壁纸按修改时间排序展示(索引 1=最早添加, 最大=最新), 一行最多 4 个向下排;
    - 每个壁纸缩略图: 单击右下角加绿勾并应用为当前壁纸, 双击放大预览,
      右上角红色 × 点击弹出确认框删除该壁纸。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.owner = parent
        self.setWindowTitle("个性化")
        self.setModal(True)
        self.setMinimumWidth(820)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 16)
        root.setSpacing(10)

        # 壁纸预览用分组框框起来(与下方“心跳样式”分组框样式一致)
        wallpaper_box = QGroupBox("壁纸")
        wallpaper_box.setStyleSheet("QGroupBox { font-weight: bold; margin-top: 8px; }")
        wv = QVBoxLayout(wallpaper_box)

        tips = QLabel("壁纸设置：▸ 双击放大预览 ▸ 支持图片 / mp4视频")
        tips.setContentsMargins(0, 20, 0, 8)
        tips.setWordWrap(True)
        wv.addWidget(tips)

        # 壁纸数量不限, 预览一行最多 4 个往下排 → 放入滚动区, 墙纸再多也不会撑破弹窗高度
        self.grid = QGridLayout()
        self.grid.setSpacing(12)
        self.grid.setContentsMargins(0, 0, 0, 0)
        grid_host = QWidget()
        grid_host.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)  # 竖向随内容增长
        grid_host.setLayout(self.grid)
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)         # 宽度跟随弹窗, 高度由内容/上限决定
        self.scroll.setWidget(grid_host)
        self.scroll.setMaximumHeight(440)            # 最多显示约 4 行, 多出的滚动查看
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setFrameShape(QFrame.NoFrame)
        wv.addWidget(self.scroll, 1)                 # 拉伸比 1: 占满可用高度

        self._snap = QLabel("")   # 状态提示(例如新增后显示当前壁纸索引)
        self._snap.setStyleSheet("color: #666;")
        wv.addWidget(self._snap)

        root.addWidget(wallpaper_box)

        self._build_style_section(root)
        self._build_render_section(root)

        self.refresh_tiles()

    def _build_style_section(self, root):
        """个性化弹窗第二节：心跳“开始监控”样式与配色。
        - 样式名称固定为 heartbeat(当前心跳外圈即默认样式);
        - 监控按钮外圈/内圈颜色、“开始监控”文字颜色 各提供一个调色板按钮;
        - 点“保存配色”写入 conf(json), 重启软件自动恢复。"""
        conf = getattr(self.owner, "conf", None)

        def cur(name, default):
            if conf is None:
                return default
            return str(getattr(conf, name, default) or default)

        outer = cur("wave_outer_color", "#8CC8FF")
        inner = cur("wave_inner_color", "#78B9F5")
        text = cur("wave_text_color", "#FFFFFF")
        style_key = cur("wave_style", "heartbeat")      # heartbeat / snowflake

        box = QGroupBox("action样式")
        box.setStyleSheet("QGroupBox { font-weight: bold; margin-top: 8px; }")
        v = QVBoxLayout(box)

        # 样式选择器: 心跳(heartbeat) / 雪花(snowflake)
        style_row = QHBoxLayout()
        style_row.addWidget(QLabel("样式选择:"))
        style_row.setContentsMargins(0, 20, 0, 8)
        self.style_combo = QComboBox()
        # 下拉项: (显示名, 内部key)。heartbeat 显示名由“heartbeat”改为“心跳”。
        self._style_options = [("心跳", "heartbeat"), ("雪花", "snowflake")]
        for disp, key in self._style_options:
            self.style_combo.addItem(disp, key)
        idx = next((i for i, (d, k) in enumerate(self._style_options)
                    if k == style_key), 0)
        self.style_combo.setCurrentIndex(idx)
        self.style_combo.setToolTip("选择“开始监控”的展示样式")
        style_row.addWidget(self.style_combo)
        style_row.addStretch(1)
        v.addLayout(style_row)

        # 三个可调色的调色板按钮: 外圈 / 内圈 / 文字
        self.color_buttons = {}
        for key, label_text, default in (
            ("outer", "监控按钮外圈颜色", outer),
            ("inner", "监控按钮内圈颜色", inner),
            ("text", "“开始监控”文字颜色", text),
        ):
            row = QHBoxLayout()
            row.addWidget(QLabel(label_text + ":"))
            btn = QPushButton()
            btn.setFixedSize(48, 28)
            btn.setCursor(Qt.PointingHandCursor)
            btn._hex = default.upper()
            btn.setStyleSheet("background-color: %s; border: 1px solid #999; border-radius: 4px;" % btn._hex)
            btn.setToolTip("点击打开调色板选择颜色")
            btn.clicked.connect(lambda checked=False, k=key: self._pick_color(k))
            self.color_buttons[key] = btn
            row.addWidget(btn)
            row.addStretch(1)
            v.addLayout(row)

        # 保存按钮 + 提示
        save_row = QHBoxLayout()
        btn_save = QPushButton("保存配色")
        btn_save.setCursor(Qt.PointingHandCursor)
        btn_save.clicked.connect(self._save_wave_style)
        save_row.addWidget(btn_save)
        self._style_hint = QLabel("")
        self._style_hint.setStyleSheet("color: #2e7d32;")
        save_row.addWidget(self._style_hint)
        save_row.addStretch(1)
        v.addLayout(save_row)

        root.addWidget(box)

    def _pick_color(self, key):
        """打开调色板选择颜色, 更新对应色块按钮"""
        btn = self.color_buttons[key]
        current = QColor(getattr(btn, "_hex", "#ffffff"))
        color = QColorDialog.getColor(current, self, "选择颜色")
        if color.isValid():
            hexv = color.name().upper()
            btn._hex = hexv
            btn.setStyleSheet("background-color: %s; border: 1px solid #999; border-radius: 4px;" % hexv)

    def _save_wave_style(self):
        """把弹窗里选的样式(心跳/雪花)与配色写入 conf(json), 并立即应用到当前界面"""
        conf = getattr(self.owner, "conf", None)
        if conf is None:
            QMessageBox.warning(self, "提示", "配置文件未加载, 无法保存配色")
            return
        style_key = self.style_combo.currentData()
        if style_key not in ("heartbeat", "snowflake"):
            style_key = "heartbeat"
        conf.wave_style = style_key
        conf.wave_outer_color = self.color_buttons["outer"]._hex.upper()
        conf.wave_inner_color = self.color_buttons["inner"]._hex.upper()
        conf.wave_text_color = self.color_buttons["text"]._hex.upper()
        try:
            conf.update_wave_style_configure()
        except Exception as e:
            QMessageBox.warning(self, "提示", "保存配色失败: %s" % e)
            return
        self.owner.apply_wave_style()          # 立即应用到当前界面
        self._style_hint.setText("已保存并应用 ✓")

    # ---------------- 渲染模式(action样式 下方新增分组) ----------------
    def _build_render_section(self, root):
        """个性化弹窗第三节: 视频壁纸渲染模式单选(gpu / cpu)。

        - 默认 gpu(不开启 CPU), 与历史 GPU 渲染逻辑完全一致;
        - cpu 为新增的 OpenCV 软件渲染组件(仅对 mp4 视频壁纸生效, 图片壁纸无关);
        - 切换仅保存配置(conf), 不即时重建正在播放的媒体会话 —— 新模式在下次
          应用视频壁纸/重启时按配置生效, 避免播放中热切换触发显卡驱动竞态。
        """
        conf = getattr(self.owner, "conf", None)
        mode = "gpu"
        if conf is not None:
            mode = str(getattr(conf, "render_mode", "gpu") or "gpu").strip().lower()
            if mode not in ("gpu", "cpu"):
                mode = "gpu"

        box = QGroupBox("渲染模式")
        box.setStyleSheet("QGroupBox { font-weight: bold; margin-top: 8px; }")
        v = QVBoxLayout(box)

        desc = QLabel("视频壁纸的渲染方式：GPU 使用硬件加速(QtMultimedia)，CPU 使用 OpenCV 软件渲染。")
        desc.setStyleSheet("color: #666;")
        desc.setWordWrap(True)
        desc.setContentsMargins(0, 20, 0, 6)
        v.addWidget(desc)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 8)
        self._render_group = QButtonGroup(self)
        self._render_options = {}
        for key, label, tip in (
            ("gpu", "GPU渲染", "使用 QtMultimedia 硬件解码, CPU 占用低, 默认推荐"),
            ("cpu", "CPU渲染", "使用 OpenCV 软件逐帧渲染, 兼容部分老旧/无加速环境"),
        ):
            rb = QRadioButton(label)
            rb.setChecked(mode == key)
            rb.setToolTip(tip)
            rb.clicked.connect(lambda checked=False, k=key: self._on_render_clicked(k))
            self._render_group.addButton(rb)
            self._render_options[key] = rb
            row.addWidget(rb)
        row.addStretch(1)
        v.addLayout(row)

        self._render_hint = QLabel("")
        self._render_hint.setStyleSheet("color: #888;")
        v.addWidget(self._render_hint)

        root.addWidget(box)
        self._refresh_render_hint()

    def _on_render_clicked(self, key):
        """渲染模式单选被点击(QButtonGroup 已互斥): 仅保存配置到 conf, 当前会话不做任何
        渲染操作 —— 播放中切渲染层/重建媒体会话会触发显卡驱动竞态导致卡死, 因此新模式在
        下次应用视频壁纸或重启时按配置生效(_ensure_video_player 自动选层)。"""
        if key not in ("gpu", "cpu"):
            return
        conf = getattr(self.owner, "conf", None)
        if conf is not None:
            conf.render_mode = key
            try:
                update = getattr(conf, "update_render_mode_configure", None)
                if callable(update):
                    update()
            except Exception as e:
                print("保存渲染模式失败(不影响本次应用):", repr(e))
        self._refresh_render_hint()

    def _refresh_render_hint(self):
        mode = "gpu"
        if self._render_options.get("gpu") is not None and self._render_options["gpu"].isChecked():
            mode = "gpu"
        elif self._render_options.get("cpu") is not None and self._render_options["cpu"].isChecked():
            mode = "cpu"
        name = "GPU渲染" if mode == "gpu" else "CPU渲染"
        note = "" if mode == "gpu" else "（重启后生效）"
        self._render_hint.setText("当前渲染模式：%s%s" % (name, note))

    def refresh_tiles(self):
        """按壁纸目录内容重建 4 列网格(新增框 + 按时间排序的壁纸缩略图)"""
        while self.grid.count():
            item = self.grid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
        current = getattr(self.owner, "_wallpaper_index", 1)

        COLS = 4                     # 一行最多 4 个, 超出换行往下排
        cell = 0
        add_tile = WallpaperTile(index=0, parent=self)
        add_tile.selectedChanged.connect(self._on_tile_clicked)
        self.grid.addWidget(add_tile, 0, 0)
        cell += 1

        for index, p in self.owner._list_wallpapers():
            row, col = cell // COLS, cell % COLS
            tile = WallpaperTile(path=p, index=index, selected=(index == current), parent=self)
            tile.selectedChanged.connect(self._on_tile_clicked)
            tile.previewRequested.connect(self._on_preview)
            tile.deleteRequested.connect(self._on_delete)
            self.grid.addWidget(tile, row, col)
            cell += 1
        self.grid.setColumnStretch(COLS, 1)   # 第 5 列拉伸, 各行固定 4 格左对齐
        if current and self.owner._wallpaper_path(current):
            cur_name = os.path.basename(self.owner._wallpaper_path(current))
            self._snap.setText("当前壁纸(索引 %d): %s" % (current, cur_name))
        else:
            self._snap.setText("未设置")

    def _on_tile_clicked(self, index):
        if index == 0:
            self._add_wallpaper()
            return
        if self.owner.apply_wallpaper(index):
            self.refresh_tiles()

    def _on_preview(self, index):
        p = self.owner._wallpaper_path(index)
        if not p:
            return
        if _is_video_file(p):
            # 视频壁纸: 交给系统默认播放器预览
            try:
                os.startfile(p)
            except Exception as e:
                QMessageBox.warning(self, "提示", "无法打开视频预览: %s" % e)
            return
        pix = QPixmap(p)
        if pix.isNull():
            QMessageBox.warning(self, "提示", "壁纸 %s 无法加载" % os.path.basename(p))
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("壁纸预览 · %s" % os.path.basename(p))
        dlg.setModal(True)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(8, 8, 8, 8)
        lbl = QLabel()
        if pix.width() > 960 or pix.height() > 680:
            pix = pix.scaled(960, 680, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        lbl.setPixmap(pix)
        lay.addWidget(lbl, alignment=Qt.AlignCenter)
        dlg.resize(pix.width() + 32, pix.height() + 44)
        dlg.exec_()

    def _on_delete(self, index):
        """点击壁纸右上角 ×：弹确认框, 确认后删除该壁纸文件"""
        p = self.owner._wallpaper_path(index)
        if not p:
            self._snap.setText("未找到索引 %d 的壁纸" % index)
            return
        name = os.path.basename(p)
        ret = QMessageBox.question(self, "删除壁纸",
                                   "确定要删除壁纸“%s”吗？\n删除后不可恢复。" % name,
                                   QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ret != QMessageBox.Yes:
            return
        if not self.owner.delete_wallpaper(index):
            QMessageBox.warning(self, "提示", "删除壁纸失败: %s" % name)
            return
        self._snap.setText("已删除壁纸: %s" % name)
        self.refresh_tiles()

    def _add_wallpaper(self):
        """点击“＋”：文件管理器选图片/视频 → 以原始文件名拷贝到壁纸目录(不再按序号改名)。
        新壁纸 mtime 最新 → 按时间排序索引为最后一个；同名文件则覆盖。"""
        start = os.path.expanduser("~")
        fp, _ = QFileDialog.getOpenFileName(
            self, "选择壁纸文件", start,
            "壁纸文件 (*.jpg *.jpeg *.png *.bmp *.webp *.mp4 *.avi *.mkv *.mov *.wmv);;"
            "图片 (*.jpg *.jpeg *.png *.bmp *.webp);;"
            "视频 (*.mp4 *.avi *.mkv *.mov *.wmv);;所有文件 (*.*)")
        if not fp:
            return
        ext = os.path.splitext(fp)[1].lower()
        if ext not in VIDEO_EXTS and ext not in IMAGE_EXTS:
            QMessageBox.warning(self, "提示", "不支持的文件类型: %s" % fp)
            return
        bg = self.owner.init_bg_path()
        if not os.path.isdir(bg):
            try:
                os.makedirs(bg, exist_ok=True)
            except OSError as e:
                QMessageBox.warning(self, "提示", "壁纸目录不可写: %s" % e)
                return
        name = os.path.basename(fp)
        dest = os.path.join(bg, name)
        if os.path.normcase(os.path.abspath(dest)) == os.path.normcase(os.path.abspath(fp)):
            QMessageBox.warning(self, "提示", "该文件已在壁纸目录中, 无需重复添加: %s" % name)
            return
        try:
            shutil.copyfile(fp, dest)
        except Exception as e:
            QMessageBox.warning(self, "提示", "添加壁纸失败: %s" % e)
            return
        n = self.owner._wallpaper_index_of(dest)      # 拷贝后按时间排序的索引
        # 新增壁纸: 立即生成并持久化缩略图(图片低分辨率解码 / 视频取首帧), 存入磁盘 Thumbnail 目录。
        try:
            _cached_thumb(dest, generate=True)
        except Exception as e:
            print("新增壁纸缩略图生成失败(不影响添加):", repr(e))
        typ = "视频" if ext in VIDEO_EXTS else "图片"
        idx_text = str(n) if n else "?"
        self._snap.setText("已新增%s壁纸: %s(索引 %s, 共 %d 个)"
                           % (typ, name, idx_text, self.owner._wallpaper_count()))
        self.refresh_tiles()


class CommSignal(QObject):
    """信号对象：watch 发现 FTP 文件变化并下载完成后，通过 signal_1 通知主界面"""
    signal_1 = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)


class UpgradeProgressSignal(QObject):
    """升级进度信号：后台升级线程 → 主线程 UI（Qt 自动队列投递, 跨线程安全）"""
    stage = pyqtSignal(str)              # 阶段描述: 上传固件中 / 升级中 / 升级完成 / 升级失败
    percent = pyqtSignal(int)            # 固件上传进度 0-100
    upgrade_percent = pyqtSignal(int)    # 固件刷写进度 0-100
    error = pyqtSignal(str)              # 失败详情(失败原因 + BMC 响应数据), 触发“升级失败”弹窗

    def __init__(self, parent=None):
        super().__init__(parent)


class _IpmiCustomizeDelegate(QStyledItemDelegate):
    """“常用”弹窗定制下拉框 item delegate:
    - 普通行: 文字 + 最右侧一个 ×(点击删除该定制项);
    - 最后一行: 居中的 “＋ 新增” (点击弹出新增对话框)。
    """
    X_SYMBOL = "✕"
    MARGIN_R = 4          # × 距右边缘的留白
    X_SIZE = 18           # × 的可点击区边长(方形)

    def __init__(self, add_row_index, del_rows, parent=None):
        super().__init__(parent)
        self.add_row_index = add_row_index   # 最后一行 “新增” 所在行号
        self.del_rows = set(del_rows)        # 可删除(普通定制)的行号集合

    def x_rect_for(self, row_rect):
        """按某行的可视矩形, 计算其右侧 × 的点击区矩形"""
        return QRect(row_rect.right() - self.X_SIZE - self.MARGIN_R,
                     row_rect.center().y() - self.X_SIZE // 2,
                     self.X_SIZE, self.X_SIZE)

    def paint(self, painter, option, index):
        painter.save()
        # 背景: 选中高亮 / 否则用底色
        if option.state & QStyle.State_Selected:
            painter.fillRect(option.rect, option.palette.highlight())
        elif option.state & QStyle.State_MouseOver:
            painter.fillRect(option.rect, QColor(230, 234, 240))
        else:
            painter.fillRect(option.rect, option.palette.base())

        if index.row() == self.add_row_index:
            # 新增行: 居中加粗
            painter.setPen(option.palette.windowText().color())
            f = QFont(option.font)
            f.setBold(True)
            painter.setFont(f)
            painter.drawText(option.rect, Qt.AlignCenter, "＋ 新增")
        else:
            # 普通行: 左侧文字 + 右侧 ×
            text_rect = option.rect.adjusted(8, 0, -(self.X_SIZE + self.MARGIN_R + 6), 0)
            painter.setPen(option.palette.windowText().color())
            text = index.data(Qt.DisplayRole)
            if text is None:
                text = ""
            painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft,
                             option.fontMetrics.elidedText(str(text), Qt.ElideRight, text_rect.width()))
            painter.setPen(QColor(150, 152, 156))
            painter.drawText(self.x_rect_for(option.rect), Qt.AlignCenter, self.X_SYMBOL)
        painter.restore()


class _IpmiCustomizeView(QListView):
    """定制下拉框用的下拉列表视图: 拦截鼠标点击, 处理 “× 删除” 与 “新增” 行。"""

    def __init__(self, delegate, on_delete, on_add, parent=None):
        super().__init__(parent)
        self._del = delegate
        self._on_delete = on_delete   # 回调(row)
        self._on_add = on_add         # 回调()

    def mousePressEvent(self, event):
        index = self.indexAt(event.pos())
        if index.isValid():
            row = index.row()
            if row == self._del.add_row_index:
                self._on_add()
                event.accept()
                return
            row_rect = self.visualRect(index)
            if row in self._del.del_rows and self._del.x_rect_for(row_rect).contains(event.pos()):
                self._on_delete(row)
                event.accept()
                return
        super().mousePressEvent(event)


class ManaWin(QWidget):
    # 后台线程获取“占用设备”完成后回主线程的信号(元素为 dict, 同 rdemp.get_own_machines)
    devices_fetched = pyqtSignal(list)
    # 后台线程拉取 FTP 根目录路径列表完成后回主线程的信号(元素为路径字符串)
    ftp_paths_fetched = pyqtSignal(list)

    def __init__(self):
        super().__init__()
        #self.init_splash_screen()
        self.initUI()
        self.init_msg_box()          # 镜像传输完成后的置顶提示弹窗
        # 占用设备缓存: 进程启动后后台获取一次, 供“常用”弹窗顶部设备下拉框直接使用
        self._own_machines = []
        self._ipmi_fetch_cb = None   # 常用弹窗“刷新”回填回调(获取完成时在主线程调用)
        self.devices_fetched.connect(self._on_devices_fetched)
        # 进程启动后后台获取一次设备信息(不阻塞前台, 弹窗打开时直接用缓存, 无需再等网络)
        self._start_device_fetch()
        # FTP监控路径缓存: 进程启动后获取一次(镜像配置弹窗下拉框直接用缓存)
        # 弹窗内“刷新”按钮可后台重新拉取
        self._ftp_fetch_cb = None    # 镜像配置弹窗“刷新”回填回调(获取完成时在主线程调用)
        self.ftp_paths_fetched.connect(self._on_ftp_paths_fetched)
        # 升级进度提示框(桌面右下角) + 跨线程进度信号(后台升级线程 → 主线程更新 UI)
        self.upgrade_toast = notice.ProgressToast()
        self.upgrade_sig = UpgradeProgressSignal(self)
        self.upgrade_sig.stage.connect(self._on_upgrade_stage)
        self.upgrade_sig.percent.connect(self._on_upgrade_percent)
        self.upgrade_sig.upgrade_percent.connect(self._on_upgrade_upgrade_percent)
        self.upgrade_sig.error.connect(self._on_upgrade_error)
        self._upgrade_complete_shown = False    # 升级完成提示是否已弹出(防重复/到100%再弹一次)
        # 后台预生成壁纸缩略图缓存: 进程打开后空闲时非阻塞进行, 不影响主页面加载速度
        QTimer.singleShot(300, self._start_thumb_preload)
        #sys.stdout = Stream(newText=self.onUpdateEdit)
        #self.sign.signal_1.connect(self.show_message_diaglog)
        #self.t = notice.Toast(self)
    
    def initUI(self):
        # 1. 设置窗口基本属性
        if getattr(sys, 'frozen', False):
            app_name = os.path.splitext(os.path.basename(sys.executable))[0]
        else:
            app_name = "FMana-dev"
        self.setWindowTitle(app_name)
        self.resize(1200, 800)  # 设置窗口大小（宽，高）
        
        # 加载配置文件与资源目录（供镜像配置弹窗读取/保存、按钮背景图等使用）
        self.work_path = self.init_work_path()
        try:
            self.conf = configure.Conf()
        except Exception as e:
            print("加载配置文件失败:", e)
            self.conf = None
        # FTP 文件变化监控：信号对象 + Watch 实例（点击“开始监控”按钮时 start_watch/stop_watch）
        self.sign = CommSignal()
        self.sign.signal_1.connect(self.show_message_diaglog)
        self.watch = watch.Watch(self.conf, self.sign)
        # 加载 IPMI 配置文件（供“常用”弹窗读取用户/密码/命令等）
        try:
            self.ipmi_conf = configure.IpmiConf()
        except Exception as e:
            print("加载IPMI配置文件失败:", e)
            self.ipmi_conf = None
        # FTP监控路径下拉框数据：优先从 FTP 根目录拉取，失败时回退到本地已配置路径
        if self.conf is not None:
            try:
                self.ftp_path_list = sftp.load_ftp_path()
            except Exception as e:
                print("加载FTP路径列表失败:", e)
                self.ftp_path_list = [""]
                if getattr(self.conf, "ftp_watch_path", None):
                    self.ftp_path_list.append(self.conf.ftp_watch_path)
        else:
            self.ftp_path_list = [""]
        
        # 设置窗口背景：等比铺满、随窗口大小自动缩放（背景统一放在独立目录 res/bg）。
        # 支持两种壁纸: N.jpg 静态图 与 N.mp4 循环播放视频 —— 两者处理彻底分开
        # (_apply_image_wallpaper 管图片, _apply_video_wallpaper 管视频)。
        # 任何时刻主窗口都有一张“底图”(当前图片壁纸, 或最近一次能正常显示的静态图):
        # 视频壁纸在解码/循环/切换瞬间, 底图一直垫在透明视频层下面, 杜绝黑屏/蓝屏。
        self._scaled_bg = QPixmap()          # 缓存按当前窗口大小缩放后的背景图
        self._video_mode = False             # 当前是否为视频壁纸(视频层在提供壁纸画面)
        self._bg_pixmap = QPixmap()          # 当前底图(图片壁纸原图 / 视频壁纸的兜底静态图)
        self._last_image_path = ""           # 最近一次能正常显示的静态图路径(视频失败/间隙的回退底图)
        self._last_image_name = ""
        self._restore_fallback_background()  # 先恢复兜底静态图: 即使启动即视频壁纸也不会长时间黑屏
        saved = self._saved_wallpaper_index()
        self._wallpaper_index = saved if saved else 1   # 当前应用壁纸序号(默认 1)
        self.apply_wallpaper(self._wallpaper_index)

        # 2. 设置窗口图标（任务栏缩略图）
        icon_path = os.path.join(self.init_work_path(), 'favicon-x64.ico')
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))
        
        # 3. 主界面：上下布局。上：4个功能按钮一行；下：360 心跳球动画+触发按钮
        self.main_layout = QVBoxLayout(self)

        # 上面 layout：4个功能导航按钮（水平一行排列）
        z_1layout = QHBoxLayout()
        #z_1layout.addLayout(self.initBasicInfo())
        z_1layout.addSpacing(20)

        self.btn_ftp    = QPushButton("ftp服务器")
        self.btn_mirror = QPushButton("镜像配置")
        self.btn_rdemp  = QPushButton("R&D EMP")
        self.btn_common = QPushButton("常用")
        # 镜像配置按钮：点击弹出镜像配置弹窗
        self.btn_mirror.clicked.connect(self.open_mirror_config_dialog)
        self.btn_ftp.clicked.connect(self.open_ftp_config_dialog)
        self.btn_rdemp.clicked.connect(self.open_rd_config_dialog)
        self.btn_common.clicked.connect(self.open_ipmi_dialog)
        z_1layout.addWidget(self.btn_ftp)
        z_1layout.addWidget(self.btn_mirror)
        z_1layout.addWidget(self.btn_rdemp)
        z_1layout.addWidget(self.btn_common)
        self.btn_personal = QPushButton("个性化")
        self.btn_personal.clicked.connect(self.open_personalize_dialog)
        z_1layout.addWidget(self.btn_personal)
        z_1layout.addStretch(1)   # 按钮整体靠上排列
        #z_1layout.addLayout(self.initFtpScanConfUI())

        # 触发按钮放在圆形中间：作为 wave 的子控件，用居中布局自动保持在圆心。
        # wave 直接挂在主窗口上(不在布局内)，由 move() 自由定位 —— 支持左键长按移动/调大小
        self.wave = HeartbeatCircle(self)
        self._restore_wave_size()      # 恢复上次保存的外圈大小(默认560, 最小400)
        center_box = QVBoxLayout(self.wave)
        center_box.setContentsMargins(0, 0, 0, 0)
        center_box.addStretch(1)
        self.btn_wave = QPushButton("开始监控")
        self.btn_wave.setFixedSize(140, 140)
        self.btn_wave.setCursor(Qt.PointingHandCursor)
        # 圆形按钮：内部透明、边缘发蓝白光晕、文字白色 —— 样式/配色由 apply_wave_style 驱动,
        # 默认即“心跳外圈”样式(heartbeat), 源码里不再重复硬编码配色。
        self.apply_wave_style()
        self.btn_wave.clicked.connect(self._toggle_wave)
        center_box.addWidget(self.btn_wave, alignment=Qt.AlignCenter)
        center_box.addStretch(1)

        self.main_layout.addLayout(z_1layout, stretch=1)      # 上：4个功能按钮一行
        self.main_layout.addStretch(5)                        # 底部留白(心跳球自由拖动)

        # 恢复上次保存的心跳球位置(conf.json wave-pos)，并安装“移动/调大小”事件过滤器
        self._restore_wave_pos()
        self._install_wave_drag()

    def _qcolor(self, hexstr, default):
        """解析 #RRGGBB → QColor, 非法回退 default"""
        c = QColor(str(hexstr))
        return c if c.isValid() else QColor(default)

    def _lighten(self, c, amt):
        """把 QColor 每个通道提亮 amt(0~255), 用于 hover/高亮派生色"""
        return QColor(min(255, c.red() + amt), min(255, c.green() + amt),
                      min(255, c.blue() + amt))

    def _build_wave_btn_style(self, outer, inner, text):
        """根据 外圈色/内圈色/文字色 生成“开始监控”圆形按钮的 QSS。
        结构与默认蓝白光晕相同, 仅把三处主色参数化(倒角/字号/权重不变)。"""
        def rg(c, a):
            return "rgba(%d,%d,%d,%d)" % (c.red(), c.green(), c.blue(), int(a))
        o, i, t = outer, inner, text
        o_hi = self._lighten(o, 40)
        i_hi = self._lighten(i, 30)
        return (
            "QPushButton {"
            "  background: qradialgradient(cx:0.5, cy:0.5, radius:0.5,"
            "    stop:0 " + rg(i, 0) + ","
            "    stop:0.70 " + rg(i, 0) + ","
            "    stop:0.85 " + rg(i, 55) + ","
            "    stop:0.94 " + rg(i_hi, 140) + ","
            "    stop:1.0 " + rg(i, 0) + ");"
            "  border: 2.5px solid " + rg(o, 235) + ";"
            "  border-radius: 70px;"
            "  color: " + rg(t, 255) + ";"
            "  font-size: 22px;"
            "  font-weight: bold;"
            "}"
            "QPushButton:hover {"
            "  border-color: " + rg(o_hi, 255) + ";"
            "}"
            "QPushButton:pressed {"
            "  border-color: " + rg(QColor(255, 255, 255), 255) + ";"
            "  background: qradialgradient(cx:0.5, cy:0.5, radius:0.5,"
            "    stop:0 " + rg(o, 0) + ","
            "    stop:0.85 " + rg(o, 60) + ","
            "    stop:0.94 " + rg(o_hi, 170) + ","
            "    stop:1.0 " + rg(o, 0) + ");"
            "}"
        )

    def apply_wave_style(self):
        """读取 conf 中的“心跳样式/配色”(wave-style / wave-outer-color / wave-inner-color /
        wave-text-color), 应用到心跳外圈主色、展示样式与“开始监控”按钮(外圈/内圈/文字)。
        取不到或非法时回退 heartbeat 默认蓝白配色。重启后由 conf 自动恢复。"""
        conf = self.conf
        outer = self._qcolor(getattr(conf, "wave_outer_color", "#8CC8FF") or "#8CC8FF", "#8CC8FF")
        inner = self._qcolor(getattr(conf, "wave_inner_color", "#78B9F5") or "#78B9F5", "#78B9F5")
        text  = self._qcolor(getattr(conf, "wave_text_color", "#FFFFFF") or "#FFFFFF", "#FFFFFF")
        style = str(getattr(conf, "wave_style", "heartbeat") or "heartbeat").strip().lower()
        if style not in ("heartbeat", "snowflake"):
            style = "heartbeat"
        if getattr(self, "wave", None) is not None:
            try:
                self.wave.set_style(style)
                self.wave.set_ring_color(inner)
            except Exception as e:
                print("应用心跳外圈色/样式失败:", repr(e))
        if getattr(self, "btn_wave", None) is not None:
            try:
                self.btn_wave.setStyleSheet(self._build_wave_btn_style(outer, inner, text))
            except Exception as e:
                print("应用心跳按钮样式失败:", repr(e))

    def _toggle_wave(self):
        """触发按钮：按下启动心跳波动 + FTP 文件变化监控，再按停止"""
        if self.wave.is_running():
            self.wave.stop_wave()
            self.btn_wave.setText("开始监控")
            if hasattr(self, "watch"):
                self.watch.stop_watch()
        else:
            self.wave.start_wave()
            self.btn_wave.setText("停止监控")
            if hasattr(self, "watch"):
                self.watch.start_watch()

    def _install_wave_drag(self):
        """为心跳圆 + 中间“开始监控”按钮安装事件过滤器：
        1) 从“开始监控”按钮按住拖动 → 移动整个圆(按钮点击照常, 拖动不触发点击);
        2) 从圆周上按住拖动 → 调整外圈大小(悬停显示双向箭头, 最小 400);
        移动/调大小结束后都落盘保存；未超阈值(6px)则视为“点击”。"""
        self._wave_drag = {"pressed": None, "pressed_obj": None,
                           "origin": None, "origin_size": None, "moving": False}
        self.wave.setMouseTracking(True)   # 悬停外圈时能收到移动事件, 用于切换“双向箭头”光标
        for w in (self.wave, self.btn_wave):
            w.installEventFilter(self)

    def eventFilter(self, obj, event):
        if obj in (self.wave, self.btn_wave):
            t = event.type()
            if t == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                d = self._wave_drag
                d["pressed"] = event.globalPos()
                d["pressed_obj"] = obj
                d["origin"] = (self.wave.x(), self.wave.y())
                d["origin_size"] = (self.wave.width(), self.wave.height())
                d["moving"] = False
                return False                    # 交还控件正常处理(按钮按下描边等)
            if t == QEvent.MouseMove:
                d = self._wave_drag
                pressed = event.buttons() & Qt.LeftButton
                if pressed and d["pressed"] is not None:
                    delta = event.globalPos() - d["pressed"]
                    if not d["moving"] and (abs(delta.x()) >= 6 or abs(delta.y()) >= 6):
                        d["moving"] = True      # 超过阈值 → 进入拖动
                        if d["pressed_obj"] is self.btn_wave:
                            self.btn_wave.setDown(False)   # 清除按钮“按下”高亮(不触发点击)
                    if d["moving"]:
                        if d["pressed_obj"] is self.btn_wave:
                            # 从按钮按住 → 移动整个圆
                            self._place_wave(d["origin"][0] + delta.x(),
                                             d["origin"][1] + delta.y())
                        else:
                            # 从圆周按住 → 调整外圈大小
                            self._resize_wave(d["origin_size"], delta)
                        return True             # 拖动中吞掉事件, 阻止按钮长按触发点击
                elif not pressed and obj is self.wave:
                    # 悬停外圈(未按下) → 径向双向箭头(指向圆心), 提示可拖拽调整大小
                    self.wave.setCursor(self._radial_resize_cursor(event))
            if t == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
                d = self._wave_drag
                was_dragging = d["moving"]
                d["pressed"] = d["pressed_obj"] = d["origin"] = d["origin_size"] = None
                d["moving"] = False
                if was_dragging:
                    self._save_wave_layout()    # 移动/调大小结束 → 落盘, 下次启动保持
                    return True                 # 拖拽结束不触发按钮点击
        return super().eventFilter(obj, event)

    def _place_wave(self, x, y):
        """移动心跳圆, 并夹持在窗口可视范围内(允许小部分贴边, 防止整个拖出窗口)"""
        margin = 10
        x = max(margin - self.wave.width(),  min(x, self.width() - margin))
        y = max(margin - self.wave.height(), min(y, self.height() - margin))
        self.wave.move(x, y)

    def _restore_wave_pos(self):
        """恢复上次保存的心跳圆位置(conf.json 的 wave-pos)；取不到/非法时用默认左下角位置"""
        x, y = 40, max(20, (self.height() - self.wave.height()) // 2)
        if self.conf is not None:
            try:
                p = list(getattr(self.conf, "wave_pos", None) or [])
                if len(p) >= 2:
                    x, y = int(p[0]), int(p[1])
            except (TypeError, ValueError):
                pass
        self._place_wave(x, y)

    def _save_wave_layout(self):
        """移动位置 / 调整大小结束后把 (wave-pos, wave-size) 写入 conf.json, 下次启动恢复"""
        if self.conf is not None:
            try:
                self.conf.wave_pos = [self.wave.x(), self.wave.y()]
                self.conf.wave_size = self.wave.width()
                self.conf.update_wave_pos_configure()
            except Exception as e:
                print("保存触发按钮位置/大小失败(不影响本次操作):", e)

    def _radial_resize_cursor(self, event):
        """根据鼠标相对圆心的方位，生成“经旋转、沿半径指向圆心”的双向箭头光标。
        原方案固定用 Qt.SizeFDiagCursor(永远是 45° 斜箭头)，悬停在圆周不同位置时方向都不对；
        这里按「光标位置→圆心」连线方向实时生成箭头，任何方位都垂直于圆周切线、指向圆心。"""
        cur = event.globalPos()
        center = self.wave.mapToGlobal(self.wave.rect().center())   # 圆心(全局坐标)
        vx, vy = cur.x() - center.x(), cur.y() - center.y()
        if vx == 0 and vy == 0:                       # 极端情况：恰好悬停在圆心(不应发生)
            return QCursor(Qt.SizeFDiagCursor)
        angle = math.degrees(math.atan2(vy, vx))      # 让绘制坐标系 +x 轴对齐到「圆心→光标」方向
        size = 32
        pix = QPixmap(size, size)
        pix.fill(Qt.transparent)
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.translate(size / 2.0, size / 2.0)
        painter.rotate(angle)
        # 双向箭头(沿 x 轴)：先画白色粗描边做外晕(任何背景都清晰)，再画深蓝主线
        arrow = QPainterPath()
        arrow.moveTo(-10, 0)
        arrow.lineTo(-5, -4)
        arrow.moveTo(-10, 0)
        arrow.lineTo(-5, 4)
        arrow.moveTo(-10, 0)
        arrow.lineTo(10, 0)
        arrow.moveTo(10, 0)
        arrow.lineTo(5, -4)
        arrow.moveTo(10, 0)
        arrow.lineTo(5, 4)
        painter.setPen(QPen(QColor(255, 255, 255, 255), 4.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPath(arrow)
        painter.setPen(QPen(QColor(20, 60, 140, 255), 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPath(arrow)
        painter.end()
        return QCursor(pix, size // 2, size // 2)     # 热点在箭头中心

    def _resize_wave(self, origin_size, delta):
        """按鼠标拖拽增量等比调整外圈大小(最小 400): 取位移较大的轴作为缩放量"""
        base = origin_size[0]                       # 正方形边长
        dx, dy = delta.x(), delta.y()
        step = dx if abs(dx) >= abs(dy) else dy
        side = max(400, base + step)
        self.wave.setFixedSize(side, side)

    def _restore_wave_size(self):
        """恢复上次保存的外圈大小(conf.json 的 wave-size)；取不到/非法用默认 560, 最小 400"""
        side = 560
        if self.conf is not None:
            try:
                side = int(getattr(self.conf, "wave_size", 0) or 560)
            except (TypeError, ValueError):
                pass
        self.wave.setFixedSize(max(400, side), max(400, side))

    def _res_path(self, name):
        """在候选资源目录中查找文件，返回存在的绝对路径；找不到返回 None"""
        bases = [
            self.init_bg_path(),   # 背景图片独立目录
            self.init_work_path(),
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "res"),
        ]
        for base in bases:
            p = os.path.join(base, name)
            if os.path.exists(p):
                return p
        return None

    def _list_wallpapers(self):
        """壁纸目录下所有壁纸, 按文件修改时间升序排列(最早添加=索引 1, 最新=最大索引)。
        返回 [(index, path), ...]，index 为按时间排序的 1 起索引值；
        文件名保留原始名称(不再按序号改名)。"""
        bg = self.init_bg_path()
        files = []
        if os.path.isdir(bg):
            for name in os.listdir(bg):
                if not os.path.isfile(os.path.join(bg, name)):
                    continue
                ext = os.path.splitext(name)[1].lower()
                if ext in _SUPPORTED_EXTS:
                    files.append(os.path.join(bg, name))
        files.sort(key=lambda p: os.path.getmtime(p))   # 时间升序
        return [(i + 1, p) for i, p in enumerate(files)]

    def _wallpaper_path(self, index):
        """返回按时间排序索引 index(1 起)对应的壁纸路径；不存在返回 None"""
        for i, p in self._list_wallpapers():
            if i == index:
                return p
        return None

    def _wallpaper_index_of(self, path):
        """返回指定壁纸文件的按时间排序索引(1 起)；不在列表中返回 0"""
        target = os.path.normcase(os.path.abspath(path))
        for i, p in self._list_wallpapers():
            if os.path.normcase(os.path.abspath(p)) == target:
                return i
        return 0

    def _wallpaper_count(self):
        """当前壁纸数量"""
        return len(self._list_wallpapers())

    def delete_wallpaper(self, index):
        """删除按时间排序索引 index 对应的壁纸文件(图片/视频)；成功返回 True。
        若删除的正是当前正在应用的壁纸, 复位 _wallpaper_index 以便回退到默认。"""
        p = self._wallpaper_path(index)
        if not p:
            return False
        try:
            os.remove(p)
        except OSError as e:
            print("删除壁纸失败:", p, repr(e))
            return False
        delete_thumb(p)                          # 联动删除该壁纸的磁盘缩略图与内存缓存
        if getattr(self, "_wallpaper_index", None) == index:
            self._wallpaper_index = 0      # 复位: 等待重新选中/下次启动回退默认
            # 选中的壁纸被删除: 同时清掉 conf 里的选择(序号+文件名), 避免重启后
            # 按旧序号错位到别的壁纸(甚至播放失败的 mp4 → 黑屏)。
            self._wallpaper_name = ""
            if self.conf is not None:
                try:
                    self.conf.wallpaper_index = 1
                    self.conf.wallpaper_name = ""
                    self.conf.update_wallpaper_configure()
                except Exception as e:
                    print("清理已删除壁纸的配置失败(不影响本次操作):", e)
        return True

    def _restore_fallback_background(self):
        """启动时把 conf 记录的“兜底静态图”(wallpaper-fallback, 最近一次能正常显示的静态图)
        恢复为底图: 用户上次选的是 mp4 时, 视频解码未就绪/播放期间始终有静态底图垫底,
        不会黑屏; 之后再按存档壁纸 apply_wallpaper 覆盖为最终壁纸。"""
        if self.conf is None:
            return
        try:
            name = str(getattr(self.conf, "wallpaper_fallback", "") or "").strip()
        except Exception:
            name = ""
        if not name:
            return
        p = os.path.join(self.init_bg_path(), name)
        if not (os.path.isfile(p) and _is_image_file(p)):
            return
        pix = _load_bg_pixmap(p, self.width(), self.height())
        if pix.isNull():
            return
        self._bg_pixmap = pix
        self._last_image_path = p
        self._last_image_name = name
        self._rescale_background(self.width(), self.height())

    def _saved_wallpaper_index(self):
        """恢复用户上次选中的壁纸索引(按时间排序, 1 起)。取不到/对应文件不存在时返回 0(调用方回退默认 1)。

        优先按文件名(wallpaper-name)匹配：增删壁纸后“按修改时间排序的序号”会整体错位,
        但文件名不变, 这样用户选中的那张 jpg 不会被悄悄换成别的壁纸(甚至换成播放失败的
        mp4 → 看起来就是黑屏)。文件名已不存在(被删除)时, 回退到历史序号(wallpaper-index,
        兼容旧配置), 同样校验文件真实存在。
        """
        if self.conf is None:
            return 0
        # 1) 首选: 按文件名恢复
        try:
            name = str(getattr(self.conf, "wallpaper_name", "") or "").strip()
            if name:
                p = os.path.join(self.init_bg_path(), name)
                ext = os.path.splitext(name)[1].lower()
                if os.path.isfile(p) and ext in _SUPPORTED_EXTS:
                    return self._wallpaper_index_of(p)      # 当前序号(可能已变, 以它为准)
        except Exception as e:
            print("按文件名恢复壁纸失败(改用序号):", e)
        # 2) 回退: 历史序号(仅限旧配置)
        idx = 1
        try:
            idx = int(getattr(self.conf, "wallpaper_index", 1) or 1)
        except (TypeError, ValueError):
            idx = 1
        if idx < 1:
            idx = 1
        return idx if self._wallpaper_path(idx) else 0

    def apply_wallpaper(self, index):
        """应用指定序号壁纸为当前窗口背景, 分两条独立处理路径:
        - jpg/jpeg/png/bmp/webp → _apply_image_wallpaper: 静态图铺底;
        - mp4/avi/mkv/mov/wmv  → _apply_video_wallpaper: QtMultimedia 循环播放(透明视频层垫在底图之上)。
        两条路径都会把“最近一张能正常显示的静态图”留作底图 —— 切换瞬间不暴露黑屏/蓝屏。
        切换成功返回 True。"""
        path = self._wallpaper_path(index)
        if not path:
            return False
        if _is_video_file(path):
            return self._apply_video_wallpaper(index, path)
        return self._apply_image_wallpaper(index, path)

    # ---------------- 图片壁纸(jpg)处理: 与视频逻辑完全隔开 ------------------------
    def _apply_image_wallpaper(self, index, path):
        """切换到静态图壁纸: 停/隐视频层 → 加载图片(过大先安全降采样) → 铺底 → 落盘。
        图片按 cover 铺满窗口(不变形, 溢出裁剪); 同时记为本进程内“兜底静态图”。
        加载失败返回 False 且保持当前壁纸不动。"""
        pix = _load_bg_pixmap(path, self.width(), self.height())
        if pix.isNull():
            return False
        self._stop_video_wallpaper()          # 停播视频并隐藏视频层, 不再残留旧视频帧
        self._video_mode = False
        self._bg_pixmap = pix
        self._last_image_path = path          # 记住最近一张能正常显示的静态图
        self._last_image_name = os.path.basename(path)
        self._wallpaper_index = index
        self._wallpaper_name = self._last_image_name
        self._rescale_background(self.width(), self.height())
        self.update()
        self._save_wallpaper_choice()
        return True

    # ---------------- 视频壁纸(mp4)处理: 与图片逻辑完全隔开 ------------------------
    def _apply_video_wallpaper(self, index, path):
        """切换到 mp4 视频壁纸: 保留底图(当前图片 / 最近一张能正常显示的静态图)继续垫底,
        先抽新视频首帧盖住画面层, 再开始解码播放 —— 从进入视频到首帧就绪全程有画面, 不黑屏。
        播放失败由 _on_video_stall 回退到底图并修正 conf(重启不黑屏)。"""
        base = getattr(self, "_last_image_path", "")
        if base and os.path.isfile(base):
            pix = _load_bg_pixmap(base, self.width(), self.height())
            if not pix.isNull():
                self._bg_pixmap = pix          # 底图 = 最近一张能正常显示的静态图
        self._video_mode = True                # 视频层在提供壁纸画面
        self._rescale_background(self.width(), self.height())
        self._play_video_wallpaper(path)       # 内部: 停旧视频 → 首帧兜底 → 加载/播放 → 看门狗
        self._wallpaper_index = index
        self._wallpaper_name = os.path.basename(path)
        self._save_wallpaper_choice()
        return True

    def _save_wallpaper_choice(self):
        """把当前壁纸选择(序号 + 文件名)与兜底静态图文件名写入 conf.json, 重启恢复同一张。"""
        if self.conf is None:
            return
        try:
            self.conf.wallpaper_index = self._wallpaper_index
            self.conf.wallpaper_name = getattr(self, "_wallpaper_name", "")
            self.conf.wallpaper_fallback = getattr(self, "_last_image_name", "")
            self.conf.update_wallpaper_configure()
        except Exception as e:
            print("保存壁纸选择失败(不影响本次应用):", e)

    # ---------------- 视频壁纸(mp4)播放: QtMultimedia(GPU) / OpenCV(CPU) ----------------
    def _ensure_video_player(self):
        """懒创建视频壁纸渲染层(仅当用到 mp4 时才创建)。

        按当前配置的渲染模式选层:
        - gpu(默认) → VideoWallpaperView: QtMultimedia + QGraphicsVideoItem 硬件解码渲染;
        - cpu        → CvVideoWallpaperView: OpenCV 逐帧软件渲染(QTimer + QImage 上屏)。
        两种渲染层都实现同一套接口(load/stop/set_poster/set_rendering/set_known_native +
        errorOccurred/mediaReady 信号), 主窗口其余播放/后台化/失败回退逻辑完全复用。

        注意: 渲染层只在“应用视频壁纸”这个自然播放边界创建。个性化弹窗里切换渲染模式
        只保存配置(conf), 不在这里即时重建正在播放的会话 —— 避免播放中拆建媒体会话触发
        显卡驱动竞态导致卡死/蓝屏。新模式在下一次应用/重启视频壁纸时按配置生效。"""
        if getattr(self, "_wallpaper_view", None) is not None:
            return
        if self._current_render_mode() == "cpu":
            # CPU 软件渲染: 不依赖 Media Foundation, 不需 _force_media_foundation
            view = CvVideoWallpaperView(self)
        else:
            # GPU(默认): 与历史逻辑完全一致 —— QtMultimedia 硬件解码
            _force_media_foundation()      # 先停用 DirectShow, 让 QtMultimedia 强制走 Media Foundation
            view = VideoWallpaperView(self)
        view.setGeometry(0, 0, self.width(), self.height())
        view.errorOccurred.connect(self._on_video_stall)
        view.mediaReady.connect(self._on_video_media_ready)
        view.lower()                        # 垫底: 按钮/心跳球等绘制在其上方
        self._wallpaper_view = view
        # 看门狗: 播放后长时间仍无可播画面 → 判定失败并提示
        wd = QTimer(self)
        wd.setSingleShot(True)
        wd.timeout.connect(lambda: self._on_video_stall("播放超过 8 秒仍未输出画面"))
        self._video_watchdog = wd
        self._video_stall_shown = False

    def _current_render_mode(self):
        """返回当前配置的渲染模式(gpu/cpu, 非法值回退 gpu —— 默认不开启 CPU)。"""
        mode = "gpu"
        if self.conf is not None:
            try:
                mode = str(getattr(self.conf, "render_mode", "gpu") or "gpu").strip().lower()
            except Exception:
                mode = "gpu"
        return mode if mode in ("gpu", "cpu") else "gpu"

    def _on_video_media_ready(self):
        """媒体已可播放 → 取消看门狗(避免误报)"""
        wd = getattr(self, "_video_watchdog", None)
        if wd is not None:
            wd.stop()

    def _on_video_stall(self, detail=""):
        """视频壁纸解码/播放失败 → 自动回退到最后一张能正常显示的静态图(避免长时间黑屏,
        也不把“播放失败的壁纸序号”记进 conf → 下次启动不会又是黑屏), 并弹窗提示一次。"""
        if getattr(self, "_video_stall_shown", False):
            return
        self._video_stall_shown = True
        wd = getattr(self, "_video_watchdog", None)
        if wd is not None:
            wd.stop()
        if detail:
            hint = ("无法播放该视频(系统媒体后端打开/解码失败)。" + NL
                    + "详细信息: %s" % detail)
        else:
            hint = ("无法播放该视频：文件可能损坏、编码不受系统支持，"
                    + "或系统缺少解码器。")
        view = getattr(self, "_wallpaper_view", None)
        if view is not None:
            hint += NL + "文件: %s" % getattr(view, "_media_path", None)
        print("视频壁纸播放失败, 已回退到上一张静态壁纸:", hint)
        # 关键: 先把选择从失败的视频上撤下来, 再弹窗 —— 回退失败也要正常提示
        try:
            self._revert_from_video_fail()
        except Exception as e:
            print("视频壁纸失败回退异常(仅提示, 不中断):", repr(e))
        try:
            QMessageBox.warning(self, "视频壁纸播放失败",
                                "无法播放当前视频, 已自动回退到上一张静态壁纸。" + NL
                                + "%s" + NL
                                + "建议改选 jpg 图片壁纸, 或将视频转换为 H.264 编码的 .mp4。"
                                % hint)
        except Exception:
            pass

    def _revert_from_video_fail(self):
        """视频壁纸播放失败时的回退: 停并隐藏视频层、退出视频模式。
        底图(当前图片壁纸 / 最近一张能正常显示的静态图)本就一直垫在下面, 直接保留即可;
        同步修正 conf 的选择为底图, 保证重启后不再启动到播放失败的视频(黑屏)。"""
        self._stop_video_wallpaper()
        self._video_mode = False
        img_path = getattr(self, "_last_image_path", "")
        if img_path and os.path.isfile(img_path) and not self._bg_pixmap.isNull():
            self._wallpaper_index = self._wallpaper_index_of(img_path)
            self._wallpaper_name = os.path.basename(img_path)
            if self.conf is not None:
                try:
                    self.conf.wallpaper_index = self._wallpaper_index
                    self.conf.wallpaper_name = self._wallpaper_name
                    self.conf.wallpaper_fallback = self._last_image_name
                    self.conf.update_wallpaper_configure()
                except Exception as e:
                    print("回退后保存壁纸选择失败(不影响本次显示):", e)
            self.update()
        else:
            # 从来没有过能正常显示的静态图: 退到深色底, 并把 conf 选择清回默认 1
            self._bg_pixmap = QPixmap()
            self._scaled_bg = QPixmap()
            self._wallpaper_index = 0
            if self.conf is not None:
                try:
                    self.conf.wallpaper_index = 1
                    self.conf.wallpaper_name = ""
                    self.conf.wallpaper_fallback = ""
                    self.conf.update_wallpaper_configure()
                except Exception:
                    pass
            self.update()

    def _play_video_wallpaper(self, path):
        """切换到 mp4 视频壁纸并循环播放(QtMultimedia 硬件解码, 不再用 OpenCV 逐帧解码)。
        顺序: 停旧视频 → 显示视频层 → 抽新视频首帧盖住画面层(解码未就绪也不黑屏,
        首帧兜底 + 主窗口静态底图双重垫底) → 加载并播放 → 重启看门狗(超时判失败回退)。"""
        self._ensure_video_player()
        view = self._wallpaper_view
        wd = getattr(self, "_video_watchdog", None)
        if wd is not None:
            wd.stop()
        view.stop()                           # 先停掉上一条媒体(主窗口底图仍在, 画面不黑)
        self._video_stall_shown = False
        try:
            view.setVisible(True)             # 视频层接管壁纸显示
        except Exception:
            pass
        # 首帧兜底: 用 OpenCV 提前抽出新视频首帧盖在画面层上(铺满居中), 播放器
        # 打开/解码未就绪前不再透出主窗口深色底 —— 杜绝启动/切换瞬间的黑屏。
        poster = QPixmap()
        try:
            img = _video_first_frame(path, 2560, 2560)
            if img is not None and not img.isNull():
                poster = QPixmap.fromImage(img)
        except Exception as e:
            print("视频壁纸: 首帧兜底提取失败:", repr(e))
        view.set_poster(poster)
        view.load(path)
        # 用 OpenCV 提前问出真实分辨率并 seed 给渲染层 —— 必须在 load() 之后调用,
        # 因为 load() 内部会重置 _known_native 等待后端上报; 之后 seed 才能真正生效,
        # 保证 nativeSizeChanged 晚到/不到时, 视频矩形也是与源同宽高比的 cover(不 letterbox)。
        try:
            nw, nh = _video_native_size(path)
            view.set_known_native(nw, nh)
        except Exception as e:
            print("视频壁纸: 原生尺寸 seed 失败(不影响播放):", repr(e))
        if wd is not None:
            wd.start(8000)                    # 8 秒内仍无可播画面 → 判定播放失败

    def _stop_video_wallpaper(self):
        """停止视频壁纸并收起/隐藏视频渲染层(切换到静态图或窗口关闭时调用)。
        隐藏视频层后, 主窗口底图(当前图片壁纸)完全接管显示, 不再残留任何旧视频帧。"""
        wd = getattr(self, "_video_watchdog", None)
        if wd is not None:
            wd.stop()
        view = getattr(self, "_wallpaper_view", None)
        if view is not None:
            view.stop()
            try:
                view.setVisible(False)
            except Exception:
                pass


    def _start_thumb_preload(self):
        """启动后台壁纸缩略图预载(幂等): 仅扫/解码当前壁纸目录, 全程后台线程, 不阻塞主界面。"""
        try:
            _ThumbManager.instance().start_once(self.init_bg_path())
        except Exception as e:
            print("启动壁纸缩略图后台预载失败:", repr(e))

    def open_personalize_dialog(self):
        """个性化按钮：弹出壁纸设置弹窗。"""
        self._start_thumb_preload()      # 保险: 若进程刚启动用户就点开, 确保后台预载已在跑
        dlg = WallpaperDialog(self)
        dlg.exec_()

    def open_mirror_config_dialog(self):
        """镜像配置按钮：弹出配置对话框（保存地址/监控路径/保存天数/每日数量/
        镜像白名单列表(新增/修改/删除)/保存按钮）"""
        dlg = QDialog(self)
        dlg.setWindowTitle("镜像配置")
        dlg.setModal(True)
        dlg.setMinimumWidth(520)
        self._mirror_dlg = dlg
        conf = self.conf

        form = QFormLayout()
        form.setSpacing(12)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)

        # 1) 镜像保存地址：只读输入框 + 浏览按钮
        default_storage = getattr(conf, "storage_image_path", "") if conf else ""
        self.mirror_storage_line = QLineEdit(default_storage)
        self.mirror_storage_line.setReadOnly(True)
        storage_btn = QPushButton("浏览...")
        storage_btn.clicked.connect(self._choose_mirror_storage_dir)
        storage_row = QHBoxLayout()
        storage_row.addWidget(self.mirror_storage_line, 1)
        storage_row.addWidget(storage_btn)
        form.addRow("镜像保存地址", storage_row)

        # 2) FTP监控路径：下拉选择框(数据来自进程启动时缓存的 self.ftp_path_list,
        #    可下拉选择也可手动输入) + 右侧刷新按钮(参考“常用”菜单设备下拉框刷新实现)
        self.mirror_watch_combo = QComboBox()
        self.mirror_watch_combo.setEditable(True)
        self.mirror_watch_combo.setInsertPolicy(QComboBox.NoInsert)
        if not getattr(self, "ftp_path_list", None):
            self.ftp_path_list = [""]
        cur_watch = getattr(conf, "ftp_watch_path", "") if conf else ""
        self._repopulate_ftp_combo(self.mirror_watch_combo, self.ftp_path_list, cur_watch)

        # 刷新按钮: 旋转箭头图标(取自 res/refresh.png), 无文字; 缩短宽度且高度与下拉框一致
        self.ftp_refresh_btn = QPushButton()
        _refresh_icon = self._res_path("refresh.png")
        self.ftp_refresh_btn.setIcon(QIcon(_refresh_icon) if _refresh_icon else self._gray_refresh_icon())
        self.ftp_refresh_btn.setToolTip("刷新FTP路径列表")
        self.ftp_refresh_btn.setFixedWidth(32)   # 缩短按钮: 仅容纳图标
        self.ftp_refresh_btn.setFixedHeight(self.mirror_watch_combo.sizeHint().height())
        self.ftp_refresh_btn.setCursor(Qt.PointingHandCursor)
        self.ftp_refresh_btn.setStyleSheet("""
            QPushButton {
                background-color: #f2f4f7;
                border: 1px solid #c9ced4;
                border-radius: 6px;
            }
            QPushButton:hover {
                background-color: #e1e5ea;
                border-color: #aab2bb;
            }
            QPushButton:pressed {
                background-color: #d2d7dd;
            }
        """)
        self.ftp_refresh_btn.clicked.connect(self._refresh_mirror_ftp_paths)
        # 点击刷新的提示用轻量提示框(notice.Toast), 放在弹窗中间
        self._ftp_refresh_toast = notice.Toast(self._mirror_dlg)

        ftp_row = QHBoxLayout()
        ftp_row.addWidget(self.mirror_watch_combo, 1)
        ftp_row.addSpacing(3)                # 刷新按钮与下拉框之间的间隔
        ftp_row.addWidget(self.ftp_refresh_btn)
        form.addRow("FTP监控路径", ftp_row)

        # 3) 最大保存天数
        default_day = str(getattr(conf, "storage_max_day", "")) if conf else ""
        self.mirror_maxday_line = QLineEdit(default_day)
        self.mirror_maxday_line.setPlaceholderText("例如 3")
        form.addRow("最大保存天数", self.mirror_maxday_line)

        # 4) 每日最大保存数量
        default_perday = str(getattr(conf, "storage_max_perday", "")) if conf else ""
        self.mirror_maxperday_line = QLineEdit(default_perday)
        self.mirror_maxperday_line.setPlaceholderText("例如 5")
        form.addRow("每日最大保存数量", self.mirror_maxperday_line)

        # 5) 镜像白名单(image-watch): 展示/新增/修改/删除监控的文件名列表
        #    数据来自 conf.image_watch(精确文件名), 保存时写回配置
        self.mirror_watch_list = QListWidget()
        self.mirror_watch_list.setSelectionMode(QListWidget.SingleSelection)
        self.mirror_watch_list.setFixedHeight(160)
        self._load_image_watch_items(conf)

        # image-watch 管理按钮: 新增 / 修改 / 删除
        watch_add_btn = QPushButton("新增")
        watch_edit_btn = QPushButton("修改")
        watch_del_btn = QPushButton("删除")
        watch_add_btn.clicked.connect(self._add_image_watch_item)
        watch_edit_btn.clicked.connect(self._edit_image_watch_item)
        watch_del_btn.clicked.connect(self._delete_image_watch_item)
        watch_btn_row = QHBoxLayout()
        watch_btn_row.addStretch(1)
        watch_btn_row.addWidget(watch_add_btn)
        watch_btn_row.addWidget(watch_edit_btn)
        watch_btn_row.addWidget(watch_del_btn)

        watch_layout = QVBoxLayout()
        watch_layout.addWidget(self.mirror_watch_list)
        watch_layout.addLayout(watch_btn_row)
        form.addRow("文件匹配规则", watch_layout)

        # 6) 保存按钮
        save_btn = QPushButton("保存")
        save_btn.setFixedHeight(36)
        save_btn.clicked.connect(self._save_mirror_config)
        form.addRow(save_btn)

        dlg.setLayout(form)
        dlg.exec_()

    def _choose_mirror_storage_dir(self):
        """镜像保存地址：弹出文件夹选择框"""
        start = self.mirror_storage_line.text() or "D:/"
        path = QFileDialog.getExistingDirectory(self._mirror_dlg, "选择镜像保存目录", start)
        if path:
            self.mirror_storage_line.setText(path)

    def _repopulate_ftp_combo(self, combo, path_list, cur_watch):
        """按给定路径列表重建 FTP监控路径下拉框, 并尽量恢复 cur_watch 为当前值"""
        combo.blockSignals(True)
        combo.clear()
        for item in path_list:
            if item not in (combo.itemText(i) for i in range(combo.count())):
                combo.addItem(item)
        if cur_watch:
            idx = combo.findText(cur_watch)
            if idx >= 0:
                combo.setCurrentIndex(idx)
            else:
                combo.setEditText(cur_watch)
        else:
            if combo.count():
                combo.setCurrentIndex(0)
            else:
                combo.setEditText("")
        combo.blockSignals(False)

    def _show_mirror_toast(self, message):
        """在镜像配置弹窗正中间显示一条轻量提示框(notice.Toast)消息"""
        toast = getattr(self, "_ftp_refresh_toast", None)
        if toast is None:
            return
        toast.show_message(message)
        dlg = getattr(self, "_mirror_dlg", None)
        if dlg is not None:
            tl = dlg.pos()
            toast.move(tl.x() + dlg.width() // 2 - toast.width() // 2,
                       tl.y() + dlg.height() // 2 - toast.height() // 2)

    def _refresh_mirror_ftp_paths(self):
        """镜像配置弹窗 “FTP监控路径” 刷新按钮: 后台重新拉取 FTP 根目录路径列表并回填下拉框"""
        self._show_mirror_toast("正在刷新FTP路径列表..")
        self._ftp_fetch_cb = self._mirror_ftp_paths_done
        self._start_ftp_path_fetch()

    def _mirror_ftp_paths_done(self, path_list):
        """刷新完成后回填 “FTP监控路径” 下拉框(主线程执行)"""
        combo = getattr(self, "mirror_watch_combo", None)
        if combo is None:
            return
        cur = combo.currentText()
        self._repopulate_ftp_combo(combo, path_list, cur)
        self._show_mirror_toast("FTP路径列表已刷新")

    def _save_mirror_config(self):
        """镜像配置弹窗：保存按钮，写入配置文件并提示"""
        if self.conf is None:
            QMessageBox.warning(self._mirror_dlg, "提示", "配置文件未加载，无法保存")
            return
        self.conf.storage_image_path = self.mirror_storage_line.text().strip()
        self.conf.ftp_watch_path = self.mirror_watch_combo.currentText().strip()
        self.conf.storage_max_day = self.mirror_maxday_line.text().strip()
        self.conf.storage_max_perday = self.mirror_maxperday_line.text().strip()
        # 把列表中的镜像白名单写回配置(去重、去空)
        self.conf.image_watch = self._collect_image_watch_items()
        self.conf.update_scan_configure()
        # 把新路径/存储配置同步给后台监控线程: 路径变更时清空旧哈希、下载落盘走新目录
        if hasattr(self, "watch"):
            self.watch.update_watch_conf(self.conf)
        QMessageBox.information(self._mirror_dlg, "提示", "镜像配置保存成功")
        self._mirror_dlg.accept()

    # ---- image-watch 镜像白名单(监控文件名)列表管理 ----
    def _load_image_watch_items(self, conf):
        """把 conf.image_watch 的条目填充到监控列表控件(带序号前缀)"""
        watch = getattr(conf, "image_watch", None) or [] if conf else []
        if isinstance(watch, str):
            watch = [watch]
        self.mirror_watch_list.clear()
        for idx, name in enumerate(watch, 1):
            name = str(name).strip()
            if name:
                self.mirror_watch_list.addItem("%d. %s" % (idx, name))

    def _collect_image_watch_items(self):
        """从监控列表控件收集去重、去空后的镜像文件名列表(去掉序号前缀)"""
        items = []
        for i in range(self.mirror_watch_list.count()):
            text = self.mirror_watch_list.item(i).text()
            # 去掉 "N. " 序号前缀
            if ". " in text:
                text = text.split(". ", 1)[1].strip()
            text = text.strip()
            if text and text not in items:
                items.append(text)
        return items

    def _refresh_image_watch_list(self):
        """按当前列表控件中的条目重写序号前缀(新增/修改/删除后保持编号连续)"""
        names = self._collect_image_watch_items()
        self.mirror_watch_list.clear()
        for idx, name in enumerate(names, 1):
            self.mirror_watch_list.addItem("%d. %s" % (idx, name))

    def _add_image_watch_item(self):
        """新增镜像文件名到监控列表"""
        text, ok = QInputDialog.getText(self._mirror_dlg, "新增监控镜像",
                                        "请输入监控的镜像文件名(精确匹配):")
        if not ok:
            return
        name = text.strip()
        if not name:
            QMessageBox.warning(self._mirror_dlg, "提示", "镜像文件名不能为空")
            return
        items = self._collect_image_watch_items()
        if name in items:
            QMessageBox.warning(self._mirror_dlg, "提示", "该镜像文件名已存在")
            return
        items.append(name)
        self.mirror_watch_list.addItem("%d. %s" % (len(items), name))

    def _edit_image_watch_item(self):
        """修改当前选中的镜像文件名"""
        row = self.mirror_watch_list.currentRow()
        if row < 0:
            QMessageBox.warning(self._mirror_dlg, "提示", "请先选择一个要修改的镜像")
            return
        old_item = self.mirror_watch_list.item(row)
        old_name = old_item.text().split(". ", 1)[1] if ". " in old_item.text() else old_item.text()
        text, ok = QInputDialog.getText(self._mirror_dlg, "修改监控镜像",
                                        "修改监控的镜像文件名:", text=old_name)
        if not ok:
            return
        new_name = text.strip()
        if not new_name:
            QMessageBox.warning(self._mirror_dlg, "提示", "镜像文件名不能为空")
            return
        items = self._collect_image_watch_items()
        if new_name in items:
            QMessageBox.warning(self._mirror_dlg, "提示", "该镜像文件名已存在")
            return
        # 先更新列表项文本, 再重写序号(否则 _refresh 会从旧文本重新收集, 修改无效)
        old_item.setText(new_name)
        self._refresh_image_watch_list()
        self.mirror_watch_list.setCurrentRow(row)

    def _delete_image_watch_item(self):
        """删除当前选中的镜像文件名"""
        row = self.mirror_watch_list.currentRow()
        if row < 0:
            QMessageBox.warning(self._mirror_dlg, "提示", "请先选择一个要删除的镜像")
            return
        item = self.mirror_watch_list.item(row)
        name = item.text()
        ret = QMessageBox.question(self._mirror_dlg, "删除监控镜像",
                                   "确定删除监控镜像:\n%s ?" % name,
                                   QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ret != QMessageBox.Yes:
            return
        self.mirror_watch_list.takeItem(row)
        self._refresh_image_watch_list()

    def open_ftp_config_dialog(self):
        """ftp服务器按钮：弹出 FTP 服务器配置对话框"""
        dlg = QDialog(self)
        dlg.setWindowTitle("FTP服务器配置")
        dlg.setModal(True)
        dlg.setMinimumWidth(520)
        self._ftp_dlg = dlg
        conf = self.conf

        form = QFormLayout()
        form.setSpacing(12)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)

        # 1) FTP服务器地址
        default_addr = getattr(conf, "ftp_address", "") if conf else ""
        self.ftp_config_address_line = QLineEdit(default_addr)
        form.addRow("FTP服务器地址", self.ftp_config_address_line)

        # 2) FTP服务器用户
        default_user = getattr(conf, "ftp_user", "") if conf else ""
        self.ftp_config_user_line = QLineEdit(default_user)
        form.addRow("FTP服务器用户", self.ftp_config_user_line)

        # 3) FTP服务器密码（密文显示）
        default_passwd = getattr(conf, "ftp_passwd", "") if conf else ""
        self.ftp_config_passwd_line = QLineEdit(default_passwd)
        self.ftp_config_passwd_line.setEchoMode(QLineEdit.Password)
        form.addRow("FTP服务器密码", self.ftp_config_passwd_line)

        # 4) 保存按钮
        save_btn = QPushButton("保存")
        save_btn.setFixedHeight(36)
        save_btn.clicked.connect(self._save_ftp_config)
        form.addRow(save_btn)

        dlg.setLayout(form)
        dlg.exec_()

    def _save_ftp_config(self):
        """FTP服务器配置弹窗：保存按钮，写入配置文件并提示"""
        if self.conf is None:
            QMessageBox.warning(self._ftp_dlg, "提示", "配置文件未加载，无法保存")
            return
        self.conf.ftp_address = self.ftp_config_address_line.text().strip()
        self.conf.ftp_user    = self.ftp_config_user_line.text().strip()
        self.conf.ftp_passwd  = self.ftp_config_passwd_line.text().strip()
        self.conf.update_ftp_configure()
        QMessageBox.information(self._ftp_dlg, "提示", "FTP服务器配置保存成功")
        self._ftp_dlg.accept()

    def open_rd_config_dialog(self):
        """E&D EMP按钮：弹出 E&D EMP 服务器配置对话框"""
        dlg = QDialog(self)
        dlg.setWindowTitle("R&D EMP配置")
        dlg.setModal(True)
        dlg.setMinimumWidth(520)
        self._rd_dlg = dlg
        conf = self.conf

        form = QFormLayout()
        form.setSpacing(12)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)

        # 1) 自动升级：左右拨动式滑动开关（开启/关闭文字显示在按钮上）
        self.rd_auto_switch = ToggleSwitch()
        if conf:
            self.rd_auto_switch.setChecked(bool(conf.auto_upgrade), animate=False)
        form.addRow("自动升级", self.rd_auto_switch)

        # 2) 服务器地址
        default_rd_addr = getattr(conf, "RD_address", "") if conf else ""
        self.rd_address_line = QLineEdit(default_rd_addr)
        form.addRow("服务器地址", self.rd_address_line)

        # 3) 服务器端口
        default_rd_port = str(getattr(conf, "RD_port", "")) if conf else ""
        self.rd_port_line = QLineEdit(default_rd_port)
        self.rd_port_line.setPlaceholderText("例如 6633")
        form.addRow("服务器端口", self.rd_port_line)

        # 4) 用户栏
        default_rd_user = getattr(conf, "RD_user", "") if conf else ""
        self.rd_user_line = QLineEdit(default_rd_user)
        form.addRow("用户", self.rd_user_line)

        # 5) 密码栏（密文显示）
        default_rd_passwd = getattr(conf, "RD_passwd", "") if conf else ""
        self.rd_passwd_line = QLineEdit(default_rd_passwd)
        self.rd_passwd_line.setEchoMode(QLineEdit.Password)
        form.addRow("密码", self.rd_passwd_line)

        # 6) 保存按钮
        save_btn = QPushButton("保存")
        save_btn.setFixedHeight(36)
        save_btn.clicked.connect(self._save_rd_config)
        form.addRow(save_btn)

        dlg.setLayout(form)
        dlg.exec_()

    def _save_rd_config(self):
        """E&D EMP配置弹窗：保存按钮，写入配置文件并提示"""
        if self.conf is None:
            QMessageBox.warning(self._rd_dlg, "提示", "配置文件未加载，无法保存")
            return
        self.conf.auto_upgrade = self.rd_auto_switch.isChecked()
        self.conf.RD_address   = self.rd_address_line.text().strip()
        self.conf.RD_port      = self.rd_port_line.text().strip()
        self.conf.RD_user      = self.rd_user_line.text().strip()
        self.conf.RD_passwd    = self.rd_passwd_line.text().strip()
        self.conf.update_rd_configure()
        QMessageBox.information(self._rd_dlg, "提示", "R&D EMP配置保存成功")
        self._rd_dlg.accept()

    def _start_device_fetch(self):
        """后台线程获取当前“占用设备”(登录 → get_own_machines → 退出登录)。

        全程不阻塞前台(UI 线程照常响应用户)。完成后通过 devices_fetched 信号回到
        主线程, 由 _on_devices_fetched 更新缓存; 若“常用”弹窗开着且有刷新回调,
        则同时回填到弹窗的“设备”下拉框。
        """
        def worker():
            conf = getattr(self, "conf", None)
            machines = []
            try:
                rdemp.login(conf=conf)
                machines = list(rdemp.get_own_machines(conf=conf))
            except Exception as e:
                print("获取占用设备失败:", e)
            finally:
                try:
                    rdemp.logout(conf=conf)
                except Exception:
                    pass
            # 跨线程信号: Qt 自动排队投递回主线程
            self.devices_fetched.emit(machines)

        t = threading.Thread(target=worker, name="DeviceFetch", daemon=True)
        t.start()

    def _on_devices_fetched(self, machines):
        """主线程槽: 收到后台获取结果后更新缓存; 若“常用”弹窗正在等刷新结果则回填下拉框"""
        self._own_machines = list(machines or [])
        cb = self._ipmi_fetch_cb
        self._ipmi_fetch_cb = None
        if cb is not None:
            cb(self._own_machines)

    def _start_ftp_path_fetch(self):
        """后台线程拉取 FTP 根目录路径列表(与“常用”设备刷新同款异步模式)。

        全程不阻塞前台(UI 线程照常响应用户)。完成后通过 ftp_paths_fetched 信号回到
        主线程, 由 _on_ftp_paths_fetched 更新缓存; 若镜像配置弹窗开着且有刷新回调,
        则同时回填到弹窗的 “FTP监控路径” 下拉框。
        """
        def worker():
            paths = []
            try:
                paths = list(sftp.load_ftp_path())
            except Exception as e:
                print("刷新FTP路径列表失败:", e)
            # 跨线程信号: Qt 自动排队投递回主线程
            self.ftp_paths_fetched.emit(paths)

        t = threading.Thread(target=worker, name="FtpPathFetch", daemon=True)
        t.start()

    def _on_ftp_paths_fetched(self, paths):
        """主线程槽: 收到后台 FTP 路径获取结果后更新缓存; 若镜像配置弹窗正在等刷新结果则回填下拉框"""
        self.ftp_path_list = list(paths) or [""]
        cb = self._ftp_fetch_cb
        self._ftp_fetch_cb = None
        if cb is not None:
            cb(self.ftp_path_list)

    def open_ipmi_dialog(self):
        """常用按钮：弹出 IPMI 管理弹窗。

        点击时先调用 rdemp.get_own_machines() 获取当前占用设备(RDM)，作为弹窗顶部
        “设备”下拉框数据(以 machinename 显示)；选择设备后地址栏自动填入该设备的
        ipv4 字段，地址栏仍可手动输入。用户/命令下拉框数据来自 ipmi.json，发送时
        用地址栏IP + 所选账号密码 + raw 调用 ipmitool。
        """
        dlg = QDialog(self)
        dlg.setWindowTitle("常用")
        dlg.setModal(True)
        dlg.setMinimumWidth(560)
        self._ipmi_dlg = dlg
        ipmi = getattr(self, "ipmi_conf", None)

        customize = getattr(ipmi, "customize", []) or [] if ipmi else []
        commandline = getattr(ipmi, "commandline", []) or [] if ipmi else []
        if not customize:
            QMessageBox.warning(dlg, "提示", "IPMI配置文件未加载或 customize 为空，请先在 ipmi.json 中配置")
            dlg.reject()
            return
        if not commandline:
            QMessageBox.warning(dlg, "提示", "IPMI配置文件 commandline 为空，请先在 ipmi.json 中配置")
            dlg.reject()
            return

        # 0) 设备数据来自进程启动时后台获取的缓存(self._own_machines, 见 _start_device_fetch),
        #    打开弹窗不再同步等待网络; 需要最新数据可点本区域“刷新”按钮后台重新获取。
        conf = getattr(self, "conf", None)

        form = QFormLayout()
        form.setSpacing(12)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)

        # 0) 设备 + 地址 放在同一个分组框内(界面上用框框起来)
        dev_box = QGroupBox("设备信息")
        dev_box.setStyleSheet("QGroupBox { font-weight: bold; margin-top: 8px; }")
        dev_form = QFormLayout(dev_box)
        dev_form.setSpacing(12)
        # “设备”行上方留空约36
        dev_form.setContentsMargins(8, 36, 8, 8)
        dev_form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)

        # 0.1) 设备行: 下拉框(以 machinename 显示) + 刷新按钮(旋转箭头图标, 靠右) + 获取状态提示
        self.ipmi_device_combo = QComboBox()
        for m in self._own_machines:
            self.ipmi_device_combo.addItem(self._machine_display_name(m), m)
        if self.ipmi_device_combo.count() == 0:
            self.ipmi_device_combo.addItem("（无占用设备，可手动输入IP）")
            self.ipmi_device_combo.setEnabled(False)
        else:
            self.ipmi_device_combo.setCurrentIndex(0)
        self.ipmi_device_combo.currentIndexChanged.connect(self._ipmi_device_selected)

        # 刷新按钮: 旋转箭头图标(取自 res/refresh.png), 无文字; 缩短宽度且高度与下拉框一致
        self.ipmi_refresh_btn = QPushButton()
        _refresh_icon = self._res_path("refresh.png")
        self.ipmi_refresh_btn.setIcon(QIcon(_refresh_icon) if _refresh_icon else self._gray_refresh_icon())
        self.ipmi_refresh_btn.setToolTip("刷新设备信息")
        self.ipmi_refresh_btn.setFixedWidth(32)   # 缩短按钮: 仅容纳图标
        self.ipmi_refresh_btn.setFixedHeight(self.ipmi_device_combo.sizeHint().height())  # 高度与下拉框一致
        self.ipmi_refresh_btn.setCursor(Qt.PointingHandCursor)
        # 刷新按钮样式: 圆角浅底 + 悬停/按下高亮(与此前一致)
        self.ipmi_refresh_btn.setStyleSheet("""
            QPushButton {
                background-color: #f2f4f7;
                border: 1px solid #c9ced4;
                border-radius: 6px;
            }
            QPushButton:hover {
                background-color: #e1e5ea;
                border-color: #aab2bb;
            }
            QPushButton:pressed {
                background-color: #d2d7dd;
            }
        """)
        self.ipmi_refresh_btn.clicked.connect(self._ipmi_refresh_devices)
        # 点击刷新的提示改用轻量提示框(notice.Toast), 不在该行放常驻状态文字
        self._ipmi_refresh_toast = notice.Toast(self._ipmi_dlg)

        device_row = QHBoxLayout()
        device_row.addWidget(self.ipmi_device_combo, 1)
        device_row.addStretch(0)                # 把刷新按钮推到最右侧
        device_row.addSpacing(3)                # 刷新按钮与设备下拉框之间的间隔(再缩小一半)
        device_row.addWidget(self.ipmi_refresh_btn)
        dev_form.addRow("设备", device_row)

        # 0.2) IP地址输入栏（发送时作为 ipmitool -H 参数；可手动输入）
        self.ipmi_addr_line = QLineEdit()
        self.ipmi_addr_line.setPlaceholderText("例如 192.168.1.1")
        # 设备下拉框高度与地址输入框高度保持一致
        self.ipmi_device_combo.setFixedHeight(self.ipmi_addr_line.sizeHint().height())
        dev_form.addRow("地址", self.ipmi_addr_line)
        form.addRow(dev_box)
        # 有占用设备时默认选中第一台，地址栏同步填入其 ipv4
        if self.ipmi_device_combo.isEnabled():
            self._ipmi_device_selected(self.ipmi_device_combo.currentIndex())

        # 1) 定制/用户/密码 放在同一个分组框内(界面上用框框起来)
        user_box = QGroupBox("定制信息")
        user_box.setStyleSheet("QGroupBox { font-weight: bold; margin-top: 8px; }")
        user_form = QFormLayout(user_box)
        user_form.setSpacing(12)
        # “定制”行上方留空约36
        user_form.setContentsMargins(8, 36, 8, 8)
        user_form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)

        # 1.1) 定制下拉框: 数据来自 customize 的 name; 每行右侧 × 可删除, 最底行 “新增”
        self.ipmi_user_combo = QComboBox()
        self._ipmi_user_delegate = None
        self._ipmi_user_view = None
        self._ipmi_rebuild_user_combo()
        user_form.addRow("定制", self.ipmi_user_combo)

        # 选中定制后展示 cid / 用户 / 密码
        self.ipmi_cid_line = QLineEdit()
        self.ipmi_cid_line.setReadOnly(True)
        self.ipmi_show_user_line = QLineEdit()
        self.ipmi_show_user_line.setReadOnly(True)
        self.ipmi_show_passwd_line = QLineEdit()
        self.ipmi_show_passwd_line.setReadOnly(True)
        self.ipmi_show_passwd_line.setEchoMode(QLineEdit.Normal)  # 密码明文可见
        user_form.addRow("CID", self.ipmi_cid_line)
        user_form.addRow("用户", self.ipmi_show_user_line)
        user_form.addRow("密码", self.ipmi_show_passwd_line)
        self.ipmi_user_combo.currentIndexChanged.connect(self._ipmi_user_selected)

        form.addRow(user_box)

        # 空一段距离
        form.addRow("", QLabel(""))

        # 2) 命令下拉框：数据来自 commandline 的 desc
        self.ipmi_cmd_combo = QComboBox()
        for item in commandline:
            self.ipmi_cmd_combo.addItem(str(item.get("desc", "")), item)
        self.ipmi_cmd_combo.setCurrentIndex(0)
        form.addRow("命令", self.ipmi_cmd_combo)

        # 3) raw 数据展示文本框（允许手动修改）
        self.ipmi_raw_edit = QTextEdit()
        self.ipmi_raw_edit.setFixedHeight(80)
        form.addRow("RAW", self.ipmi_raw_edit)

        # 3.1) 返回数据展示文本框（展示 ipmitool 命令的返回数据，只读）
        self.ipmi_respond_edit = QTextEdit()
        self.ipmi_respond_edit.setReadOnly(True)
        self.ipmi_respond_edit.setFixedHeight(80)
        form.addRow("返回", self.ipmi_respond_edit)

        self.ipmi_cmd_combo.currentIndexChanged.connect(self._ipmi_cmd_selected)

        # 4) 发送按钮
        send_btn = QPushButton("发送")
        send_btn.setFixedHeight(36)
        send_btn.clicked.connect(self._ipmi_send)
        form.addRow(send_btn)

        # 初始显示当前选中项
        self._ipmi_user_selected(self.ipmi_user_combo.currentIndex())
        self._ipmi_cmd_selected(self.ipmi_cmd_combo.currentIndex())

        dlg.setLayout(form)
        dlg.exec_()

    def _show_ipmi_toast(self, message):
        """在“常用”弹窗正中间显示一条轻量提示框(notice.Toast)消息。

        notice.Toast.show_message 默认定位在父对象底部, 这里额外把它移到弹窗中央。
        """
        toast = getattr(self, "_ipmi_refresh_toast", None)
        if toast is None:
            return
        toast.show_message(message)
        dlg = getattr(self, "_ipmi_dlg", None)
        if dlg is not None:
            tl = dlg.pos()   # 顶层弹窗的全局坐标
            toast.move(tl.x() + dlg.width() // 2 - toast.width() // 2,
                       tl.y() + dlg.height() // 2 - toast.height() // 2)

    def _ipmi_refresh_devices(self):
        """“常用”弹窗“设备”行“刷新”按钮：后台重新获取占用设备并提示“正在获取设备信息..”。

        不阻塞前台; 提示信息用轻量提示框(notice.Toast)居中展示, 获取完成后由
        _on_devices_fetched 回调 _ipmi_on_fetch_done 回填下拉框并提示“设备信息刷新完成”。
        """
        self._show_ipmi_toast("正在获取设备信息..")
        self._ipmi_fetch_cb = self._ipmi_on_fetch_done
        self._start_device_fetch()

    def _ipmi_on_fetch_done(self, machines):
        """刷新完成后回填“设备”下拉框(主线程执行); 无占用设备时置灰并提示可手动输入。
        回填完成后在弹窗中间提示“设备信息刷新完成”。"""
        if not hasattr(self, "ipmi_device_combo"):
            return
        self.ipmi_device_combo.clear()
        machines = list(machines or [])
        for m in machines:
            self.ipmi_device_combo.addItem(self._machine_display_name(m), m)
        if self.ipmi_device_combo.count() == 0:
            self.ipmi_device_combo.addItem("（无占用设备，可手动输入IP）")
            self.ipmi_device_combo.setEnabled(False)
            if hasattr(self, "ipmi_addr_line"):
                self.ipmi_addr_line.clear()
        else:
            self.ipmi_device_combo.setEnabled(True)
            self.ipmi_device_combo.setCurrentIndex(0)
        self._show_ipmi_toast("设备信息刷新完成")

    def _gray_refresh_icon(self):
        """生成灰色的刷新(旋转箭头)图标。

        取系统标准刷新图标, 用 CompositionMode_SourceIn 把非透明像素统一染成灰色,
        返回用于按钮的 QIcon。
        """
        pix = self.style().standardIcon(QStyle.SP_BrowserReload).pixmap(16, 16)
        tinted = pix.copy()
        painter = QPainter(tinted)
        painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
        painter.fillRect(tinted.rect(), QColor("#6b7280"))
        painter.end()
        return QIcon(tinted)

    def _machine_display_name(self, m):
        """设备下拉框显示名：优先 machinename，兜底兼容 machine_name/host/name"""
        if isinstance(m, dict):
            for key in ("machinename", "machine_name", "host", "name"):
                v = m.get(key)
                if v:
                    return str(v)
        return "<未知名>"

    def _machine_ipv4(self, m):
        """设备地址提取：优先 ipv4 字段"""
        if isinstance(m, dict):
            for key in ("ipv4", "ip", "addr"):
                v = m.get(key)
                if v:
                    return str(v).strip()
        return ""

    def _ipmi_device_selected(self, index):
        """设备下拉框变化：地址栏填入所选设备的 ipv4（地址栏仍可手动输入/修改）"""
        item = self.ipmi_device_combo.itemData(index)
        if item is None:
            return
        ipv4 = self._machine_ipv4(item)
        if ipv4:
            self.ipmi_addr_line.setText(ipv4)

    def _ipmi_user_selected(self, index):
        """用户下拉框变化：展示所选用户的 cid / 账号 / 密码，并在命令为 CID切换 时按新 cid 重新拼接 raw"""
        item = self.ipmi_user_combo.itemData(index)
        if item is None:
            return
        self.ipmi_cid_line.setText(str(item.get("cid", "")))
        self.ipmi_show_user_line.setText(str(item.get("user", "")))
        self.ipmi_show_passwd_line.setText(str(item.get("passwd", "")))
        # 命令为 CID切换 时 cid 参与 raw 拼接，需随用户切换刷新展示
        self._ipmi_refresh_raw()

    def _ipmi_rebuild_user_combo(self):
        """重建定制下拉框(初始打开 / 删除 / 新增后调用)。
        数据源: self.ipmi_conf.customize; 末尾追加一行无数据的 “新增” sentinel 行。
        delegate/view 首次创建后复用, 仅刷新行号状态。
        """
        combo = self.ipmi_user_combo
        combo.blockSignals(True)
        combo.clear()
        cust = getattr(getattr(self, "ipmi_conf", None), "customize", []) or []
        for item in cust:
            combo.addItem(str(item.get("name", "")), item)
        combo.addItem("")                    # “新增” sentinel 行(无 itemData, 不与实际定制冲突)
        add_row_index = combo.count() - 1
        del_rows = set(range(add_row_index))
        if self._ipmi_user_delegate is None:
            self._ipmi_user_delegate = _IpmiCustomizeDelegate(add_row_index, del_rows)
            self._ipmi_user_view = _IpmiCustomizeView(
                self._ipmi_user_delegate,
                self._ipmi_on_user_delete,
                self._ipmi_on_user_add,
                parent=combo,
            )
            combo.setView(self._ipmi_user_view)
            combo.setItemDelegate(self._ipmi_user_delegate)
        else:
            self._ipmi_user_delegate.add_row_index = add_row_index
            self._ipmi_user_delegate.del_rows = del_rows
        combo.blockSignals(False)
        if add_row_index > 0:
            combo.setCurrentIndex(0)
        else:
            # 无任何定制项: 只余 “新增” sentinel 行, 同时清空展示栏
            for line in (getattr(self, "ipmi_cid_line", None),
                         getattr(self, "ipmi_show_user_line", None),
                         getattr(self, "ipmi_show_passwd_line", None)):
                if line is not None:
                    line.clear()

    def _ipmi_on_user_delete(self, row):
        """定制下拉框某行右侧 × 被点击: 确认后从 ipmi.json 的 customize 删除并重建下拉框"""
        conf = getattr(self, "ipmi_conf", None)
        cust = getattr(conf, "customize", []) if conf else []
        if row < 0 or row >= len(cust):
            return
        item = cust[row]
        name = str(item.get("name", "")) or "<无名称>"
        ret = QMessageBox.question(self._ipmi_dlg, "提示",
                                   "是否删除该定制信息 “%s”?" % name,
                                   QMessageBox.Yes | QMessageBox.No,
                                   QMessageBox.No)
        if ret != QMessageBox.Yes:
            return
        del cust[row]
        if conf is not None:
            conf.update_customize_configure()
        self._ipmi_rebuild_user_combo()

    def _ipmi_on_user_add(self):
        """定制下拉框 “新增” 行被点击: 弹出四行输入框(定制/CID/用户/密码), 保存到 ipmi.json 的 customize"""
        conf = getattr(self, "ipmi_conf", None)
        if conf is None:
            QMessageBox.warning(self._ipmi_dlg, "提示", "IPMI配置未加载，无法保存新增定制信息")
            return
        dlg = QDialog(self._ipmi_dlg)
        dlg.setWindowTitle("新增定制信息")
        dlg.setModal(True)
        form = QFormLayout(dlg)
        form.setSpacing(10)
        name_edit = QLineEdit(); name_edit.setPlaceholderText("定制名称")
        cid_edit = QLineEdit();  cid_edit.setPlaceholderText("CID")
        user_edit = QLineEdit(); user_edit.setPlaceholderText("用户")
        pass_edit = QLineEdit(); pass_edit.setPlaceholderText("密码")
        form.addRow("定制", name_edit)
        form.addRow("CID", cid_edit)
        form.addRow("用户", user_edit)
        form.addRow("密码", pass_edit)
        btns = QHBoxLayout()
        cancel_btn = QPushButton("取消")
        save_btn = QPushButton("保存")
        save_btn.setDefault(True)
        btns.addStretch(1)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        form.addRow(btns)
        saved = {"ok": False}
        def on_save():
            name = name_edit.text().strip()
            cid = cid_edit.text().strip()
            user = user_edit.text().strip()
            passwd = pass_edit.text().strip()
            if not name:
                QMessageBox.warning(dlg, "提示", "定制名称不能为空")
                return
            conf.customize.append({"name": name, "cid": cid, "user": user, "passwd": passwd})
            conf.update_customize_configure()
            self._ipmi_rebuild_user_combo()
            # 选中刚新增的那一项(最后一个实际定制项)
            add_row = self.ipmi_user_combo.count() - 1
            if add_row - 1 >= 0:
                self.ipmi_user_combo.setCurrentIndex(add_row - 1)
            saved["ok"] = True
            dlg.accept()
        save_btn.clicked.connect(on_save)
        cancel_btn.clicked.connect(dlg.reject)
        dlg.exec_()
        if saved["ok"]:
            self._show_ipmi_toast("新增定制信息成功")

    def _ipmi_cmd_selected(self, index):
        """命令下拉框变化：按所选命令刷新 raw 文本框内容（CID切换时拼接 cid 的 ASCII 码 + 5 个 0）"""
        self._ipmi_refresh_raw()

    def _ipmi_refresh_raw(self):
        """根据当前用户(cid)与命令(desc/raw)刷新 raw 文本框内容。
        命令为 CID切换 时，将所选用户的 cid 逐字符转 ASCII 码(0x 形式)再追加 5 个 0，接在原始 raw 数据后面。
        """
        cmd_item = self.ipmi_cmd_combo.itemData(self.ipmi_cmd_combo.currentIndex())
        if cmd_item is None:
            self.ipmi_raw_edit.setPlainText("")
            return
        raw  = str(cmd_item.get("raw", ""))
        desc = str(cmd_item.get("desc", ""))
        if "CID切换" in desc:
            user_item = self.ipmi_user_combo.itemData(self.ipmi_user_combo.currentIndex())
            cid = str(user_item.get("cid", "")) if user_item else ""
            suffix = self._cid_to_ascii_zeros(cid)
            if suffix:
                raw = (raw + " " + suffix).strip() if raw else suffix
        self.ipmi_raw_edit.setPlainText(raw)

    def _cid_to_ascii_zeros(self, cid):
        """把 cid 逐字符转 ASCII 码(十六进制 0x 小写形式)，结尾追加 5 个 0x00。
        例如 'B0X' -> '0x42 0x30 0x58 0x00 0x00 0x00 0x00 0x00'
        """
        if not cid:
            return ""
        codes = []
        for ch in cid:
            v = ord(ch)
            # ASCII 范围内直接转十六进制；否则作为单字节最大值 0xff 处理
            codes.append("0x%02x" % min(v, 0xff))
        codes += ["0x00"] * 5
        return " ".join(codes)

    def _ipmi_send(self):
        """发送按钮：用地址栏IP + 所选用户的账号密码 + raw文本框内容拼接调用 ipmitool，成功/失败均提示"""
        user_item = self.ipmi_user_combo.itemData(self.ipmi_user_combo.currentIndex())
        cmd_item  = self.ipmi_cmd_combo.itemData(self.ipmi_cmd_combo.currentIndex())
        if user_item is None or cmd_item is None:
            QMessageBox.warning(self._ipmi_dlg, "提示", "请选择用户和命令")
            return

        addr   = self.ipmi_addr_line.text().strip()
        user   = str(user_item.get("user", "")).strip()
        passwd = str(user_item.get("passwd", "")).strip()
        raw    = self.ipmi_raw_edit.toPlainText().strip()
        if not addr:
            QMessageBox.warning(self._ipmi_dlg, "提示", "请输入IP地址")
            return
        if not user:
            QMessageBox.warning(self._ipmi_dlg, "提示", "所选用户的账号为空，无法发送")
            return

        # 拼接 ipmitool 命令：ipmitool -H <ip> -U <user> -P <passwd> [raw] <raw 字节...>
        # 兼容两种数据：raw 以 "raw" 开头则直接使用；否则自动补 "raw" 关键字
        tokens = raw.split()
        if tokens and tokens[0].lower() == "raw":
            args = ["ipmitool", "-H", addr, "-U", user, "-P", passwd] + tokens
        else:
            args = ["ipmitool", "-H", addr, "-U", user, "-P", passwd, "raw"] + tokens
        print("执行IPMI命令:", " ".join(args))
        # 清空上次返回数据
        self.ipmi_respond_edit.setPlainText("")
        try:
            proc = subprocess.run(args, capture_output=True, text=True, timeout=30)
            output = ((proc.stdout or "") + (proc.stderr or "")).strip()
            # 将命令返回数据展示到 RESPOND 文本框
            self.ipmi_respond_edit.setPlainText(output)
            if proc.returncode == 0:
                QMessageBox.information(self._ipmi_dlg, "提示",
                                        "IPMI命令发送成功" + ("\n" + output if output else ""))
            else:
                QMessageBox.warning(self._ipmi_dlg, "提示",
                                    "IPMI命令发送失败(退出码 %s)" % proc.returncode
                                    + ("\n" + output if output else ""))
        except FileNotFoundError:
            self.ipmi_respond_edit.setPlainText("未找到 ipmitool 工具，请确认已安装并加入系统PATH")
            QMessageBox.warning(self._ipmi_dlg, "提示",
                                "未找到 ipmitool 工具，请确认已安装并加入系统PATH")
        except subprocess.TimeoutExpired:
            self.ipmi_respond_edit.setPlainText("IPMI命令执行超时")
            QMessageBox.warning(self._ipmi_dlg, "提示", "IPMI命令执行超时")
        except Exception as e:
            self.ipmi_respond_edit.setPlainText("IPMI命令执行异常: %s" % e)
            QMessageBox.warning(self._ipmi_dlg, "提示", "IPMI命令执行异常: %s" % e)

    def _rescale_background(self, w, h):
        """按窗口尺寸等比铺满缩放背景图（cover：不变形，溢出居中裁剪）"""
        if self._bg_pixmap.isNull() or w <= 0 or h <= 0:
            self._scaled_bg = QPixmap()
            return
        self._scaled_bg = self._bg_pixmap.scaled(
            w, h,
            Qt.KeepAspectRatioByExpanding,  # 等比放大直至铺满整个窗口
            Qt.SmoothTransformation         # 平滑缩放
        )

    def event(self, e):
        # 前台/后台切换时, 同步视频壁纸渲染: 软件窗口不在最上层/失去焦点时暂停动画渲染,
        # 降低 CPU/GPU; 回到最上层时恢复播放。
        # Qt 中 WindowActivate/WindowDeactivate 走 event(), 不经过 changeEvent()。
        t = e.type()
        if t == QEvent.WindowActivate:
            self._sync_video_rendering(True)
        elif t == QEvent.WindowDeactivate:
            self._sync_video_rendering(False)
        return super().event(e)

    def _sync_video_rendering(self, active):
        """仅对 mp4 视频壁纸生效: 前台(active=True)恢复播放, 离开前台暂停渲染。"""
        if not getattr(self, "_video_mode", False):
            return
        view = getattr(self, "_wallpaper_view", None)
        if view is not None:
            view.set_rendering(active)

    def resizeEvent(self, event):
        # 窗口大小变化时，按新尺寸自动重算背景图
        self._rescale_background(self.width(), self.height())
        # 视频壁纸渲染层跟随窗口尺寸(铺满整个窗口)
        view = getattr(self, "_wallpaper_view", None)
        if view is not None:
            view.setGeometry(0, 0, self.width(), self.height())
        # 窗口改小后把心跳圆夹回可视范围内(位置不变时不位移)
        if hasattr(self, "wave"):
            self._place_wave(self.wave.x(), self.wave.y())
        super().resizeEvent(event)

    def closeEvent(self, event):
        # 关闭窗口时停止视频壁纸播放，释放多媒体资源
        self._stop_video_wallpaper()
        super().closeEvent(event)

    def paintEvent(self, event):
        # 绘制背景: 任何时刻都先铺一张“底图”(当前图片壁纸 / 视频壁纸时最近一张能正常显示的静态图),
        # 视频画面由上层透明 VideoWallpaperView(QGraphicsVideoItem + 防闪遮罩)提供。
        # 只有从未有过任何静态图时才用深色 #060a12 兜底 —— 图片/视频之间切换、视频启动与
        # 循环回跳的瞬间, 都不会黑屏/蓝屏。
        painter = QPainter(self)
        if not self._scaled_bg.isNull():
            x = (self.width() - self._scaled_bg.width()) // 2
            y = (self.height() - self._scaled_bg.height()) // 2
            painter.drawPixmap(x, y, self._scaled_bg)
        else:
            painter.fillRect(self.rect(), QColor("#060a12"))
        painter.end()

    def init_splash_screen(self):
        # 创建启动画面
        splash_pix = QPixmap(os.path.join(self.init_bg_path(), 'screen.jpg'))  # 启动图片路径(背景图独立目录)
        splash_pix = splash_pix.scaled(
            1200, 
            800,
            Qt.KeepAspectRatio,  # 保持宽高比
            Qt.SmoothTransformation  # 平滑缩放
        )
        
        self.splash = QSplashScreen(splash_pix, Qt.WindowStaysOnTopHint)
        self.splash.setFixedSize(1200, 800)
        self.splash.show()
        
        # 显示消息
        self.splash.showMessage("正在加载应用程序...", 
                        Qt.AlignBottom | Qt.AlignCenter, 
                        Qt.white)

    def init_msg_box(self):
        # 始终置顶 + 对话框类型: 弹窗显示在最上层, 第一时间提示镜像已就绪
        self.msg_box = ImageReadyDialog(self, self.conf, self.ipmi_conf)

    def init_work_path(self):
        try:
            path = sys._MEIPASS
        except Exception:
            path = os.path.abspath("./app/res/")
        
        return path

    def init_bg_path(self):
        """背景图片专用目录：开发模式为 ./app/res/bg，打包模式为 _MEIPASS/bg；
        目录不存在时回退到资源根目录(兼容旧布局，背景图未归入独立目录的旧包)。"""
        base = self.init_work_path()
        bg = os.path.join(base, "bg")
        return bg if os.path.isdir(bg) else base

    def onUpdateEdit(self, text):
        # 调试输出框已移除，防御性处理：没有 debug_console 时直接打印
        if not hasattr(self, 'debug_console'):
            print(text)
            return
        cursor = self.debug_console.textCursor()
        cursor.movePosition(QTextCursor.End)
        cursor.insertText(text)
        self.debug_console.setTextCursor(cursor)
        self.debug_console.ensureCursorVisible()
    
    def initUI1(self):
        # 1. 设置窗口基本属性
        if getattr(sys, 'frozen', False):
            app_name = os.path.splitext(os.path.basename(sys.executable))[0]
        else:
            app_name = "FMana-dev"
        self.setWindowTitle(app_name)
        self.resize(1200, 800)  # 设置窗口大小（宽，高）
        
        # 2. 设置窗口图标（任务栏缩略图）
        icon_path = os.path.join(self.init_work_path(), 'icon.png')
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))
        
        self.conf = configure.Conf()
        #self.sign = CommSignal()
        self.work_path = self.init_work_path()
        #self.ftp_path_list = sftp.load_ftp_path()
        #self.watch = watch.Watch(self.conf, self.sign)

        m_layout = QHBoxLayout(self)
        z_1layout = QVBoxLayout(self)

        z_1layout.addLayout(self.initBasicInfo())
        z_1layout.addSpacing(20)
        z_1layout.addLayout(self.initFtpScanConfUI())
        z_1layout.addStretch()

        self.debug_console = QTextEdit()

        m_layout.addLayout(z_1layout, stretch=1)
        m_layout.addWidget(self.debug_console, stretch=5)
        m_layout.addStretch()

    def initBasicInfo(self):
        basic_info_layout = QVBoxLayout()
        ###配置页签标题
        basic_info_lable = QLabel()
        basic_info_lable.setText("基础配置信息")
        basic_info_lable.setAlignment(Qt.AlignCenter)
        ###创建配置表格
        basic_info_form_layout = QFormLayout()

        ###FTP服务器地址
        self.ftp_address_lable = QLabel()
        self.ftp_address_lable.setText("FTP服务器地址")
        self.ftp_address_line = QLineEdit()
        self.ftp_address_line.setFixedWidth(400)
#        self.ftp_address_line.setText(self.conf.ftp_address)
        basic_info_form_layout.addRow(self.ftp_address_lable, self.ftp_address_line)
        ###FTP服务器用户
        self.ftp_user_lable = QLabel()
        self.ftp_user_lable.setText("FTP服务器用户")
        self.ftp_user_line = QLineEdit()
        self.ftp_user_line.setFixedWidth(400)
        self.ftp_user_line.setText(self.conf.ftp_user)
        basic_info_form_layout.addRow(self.ftp_user_lable, self.ftp_user_line)
        ###FTP服务器密码
        self.ftp_passwd_lable = QLabel()
        self.ftp_passwd_lable.setText("FTP服务器密码")
        self.ftp_passwd_line = QLineEdit()
        self.ftp_passwd_line.setFixedWidth(400)
        self.ftp_passwd_line.setText(self.conf.ftp_passwd)
        basic_info_form_layout.addRow(self.ftp_passwd_lable, self.ftp_passwd_line)
        ###RD服务器地址
        self.rd_address_lable = QLabel()
        self.rd_address_lable.setText("R&D服务器地址")
        self.rd_address_line = QLineEdit()
        self.rd_address_line.setFixedWidth(400)
        self.rd_address_line.setText(self.conf.RD_address)
        basic_info_form_layout.addRow(self.rd_address_lable, self.rd_address_line)
        ###RD服务器端口
        self.rd_port_lable = QLabel()
        self.rd_port_lable.setText("R&D服务器端口")
        self.rd_port_line = QLineEdit()
        self.rd_port_line.setFixedWidth(400)
        self.rd_port_line.setText(self.conf.RD_port)
        basic_info_form_layout.addRow(self.rd_port_lable, self.rd_port_line)
        ###RD服务器用户
        self.rd_user_lable = QLabel()
        self.rd_user_lable.setText("R&D服务器用户")
        self.rd_user_line = QLineEdit()
        self.rd_user_line.setFixedWidth(400)
        self.rd_user_line.setText(self.conf.RD_user)
        basic_info_form_layout.addRow(self.rd_user_lable, self.rd_user_line)
        ###RD服务器密码
        self.rd_passwd_lable = QLabel()
        self.rd_passwd_lable.setText("R&D服务器密码")
        self.rd_passwd_line = QLineEdit()
        self.rd_passwd_line.setFixedWidth(400)
        self.rd_passwd_line.setText(self.conf.RD_passwd)
        basic_info_form_layout.addRow(self.rd_passwd_lable, self.rd_passwd_line)

        ###保存配置按钮
        basic_save_button = QPushButton('保存基础配置')
        basic_save_button.clicked.connect(self.saveFtpConfigure)

        basic_info_layout.addWidget(basic_info_lable)
        basic_info_layout.addLayout(basic_info_form_layout)
        basic_info_layout.addWidget(basic_save_button)
        return basic_info_layout

    def initFtpScanConfUI(self):
        scanConfLayout = QVBoxLayout()

        #配置页签标题
        image_scan_lable = QLabel()
        image_scan_lable.setText("Image转存配置")
        image_scan_lable.setAlignment(Qt.AlignCenter)

        #创建配置表格
        ConfFormLayout = QFormLayout()

        #配置镜像存储路径
        self.image_storage_line = QLineEdit()
        self.image_storage_line.setReadOnly(True)
        self.image_storage_line.setText(self.conf.storage_image_path)
        self.image_storage_line.setFixedWidth(400)
        image_storage_lable = QLabel()
        image_storage_lable.setText("镜像保存地址")
        image_storage_button = QPushButton("")
        image_storage_button.setIcon(QIcon(os.path.join(self.work_path, 'OIP-C.webp')))
        image_storage_button.setStyleSheet("""
            background-color: rgba(255, 255, 255, 50); /* 半透明背景 */
            border: 0px solid #0073df; /* 边框样式 */
            color: #000; /* 字体颜色 */
            """)
        image_storage_button.clicked.connect(self.selectImageStorageDir)
        new = QWidgetAction(self.image_storage_line)
        new.setDefaultWidget(image_storage_button)
        self.image_storage_line.addAction(new,QLineEdit.TrailingPosition)

        
        #配置镜像扫描路径
        self.image_watch_line = QComboBox()
        image_watch_lable = QLabel()
        image_watch_lable.setText("FTP监控路径")
        self.image_watch_line.addItems(self.ftp_path_list)
        self.image_watch_line.setCurrentIndex(self.ftp_path_list.index(self.conf.ftp_watch_path))
        self.image_watch_line.currentIndexChanged.connect(self.image_watch_select)
        

        self.image_save_line = QLineEdit()
        image_save_lable = QLabel()
        image_save_lable.setText("最大保存天数")
        self.image_save_line.setText(str(self.conf.storage_max_day))
        self.image_save_line.setFixedWidth(400)


        self.image_save_perday_line = QLineEdit()
        image_save_perday_lable = QLabel()
        image_save_perday_lable.setText("每日最大保存数量")
        self.image_save_perday_line.setText(str(self.conf.storage_max_perday))
        self.image_save_perday_line.setFixedWidth(400)

        ConfFormLayout.addRow(image_storage_lable, self.image_storage_line)
        ConfFormLayout.addRow(image_watch_lable, self.image_watch_line)
        ConfFormLayout.addRow(image_save_lable, self.image_save_line)
        ConfFormLayout.addRow(image_save_perday_lable, self.image_save_perday_line)


        self.image_button = QPushButton('开始监控')
        self.image_button.clicked.connect(self.saveScanConfigure)

        scanConfLayout.addWidget(image_scan_lable)
        scanConfLayout.addLayout(ConfFormLayout)
        scanConfLayout.addWidget(self.image_button)

        return scanConfLayout

    def image_watch_select(self, i):
        self.conf.ftp_watch_path = self.image_watch_line.currentText()

    def saveScanConfigure(self):
        print("Start to save scan server configuration")
        self.conf.storage_max_day = self.image_save_line.text()
        self.conf.storage_max_perday = self.image_save_perday_line.text()
        self.conf.update_scan_configure()
        self.watch.update_watch_conf(self.conf)

        self.watch.watch_enable += 1
        if self.watch.watch_enable % 2:
            self.image_button.setText("关闭监控")
            self.image_button.setStyleSheet("background-color: green")
            self.watch.start_watch()
        else:
            self.image_button.setText("开启监控")
            self.image_button.setStyleSheet("background-color: ")
            self.watch.stop_watch()

    def selectImageStorageDir(self):
        Path = QtWidgets.QFileDialog.getExistingDirectory(self, "选择文件夹", "D:/")
        if Path:
            # 显示选中的文件夹路径
            self.image_storage_line.setText(Path)
            self.conf.storage_image_path = Path

    def intiFtpUI(self):
        #frame = QFrame(self)
        #frame.setStyleSheet("border: 2px solid #5e686e; border-radius: 5px;")
        #ftp_layout = QVBoxLayout(frame)
        ftp_layout = QVBoxLayout(self)

        address_layout = QHBoxLayout()
        self.address_line = QLineEdit()
        address_lable = QLabel()
        address_lable.setText("FTP服务器地址")
        self.address_line.setText(self.conf.ftp_address)
        address_layout.addWidget(address_lable,stretch=1)
        address_layout.addWidget(self.address_line,stretch=5)

        user_layout = QHBoxLayout()
        self.user_line = QLineEdit()
        user_lable = QLabel()
        user_lable.setText("FTP服务器用户")
        self.user_line.setText(self.conf.ftp_user)
        user_layout.addWidget(user_lable,stretch=1)
        user_layout.addWidget(self.user_line,stretch=5)

        passwd_layout = QHBoxLayout()
        self.passwd_line = QLineEdit()
        passwd_lable = QLabel()
        passwd_lable.setText("FTP服务器密码")
        self.passwd_line.setText(self.conf.ftp_passwd)
        passwd_layout.addWidget(passwd_lable,stretch=1)
        passwd_layout.addWidget(self.passwd_line,stretch=5)

        ftp_lable = QLabel()
        ftp_lable.setText("FTP服务器配置")
        ftp_lable.setAlignment(Qt.AlignCenter)

        ftp_layout.addWidget(ftp_lable)
        ftp_layout.addLayout(address_layout)
        ftp_layout.addLayout(user_layout)
        ftp_layout.addLayout(passwd_layout)

        ftp_button = QPushButton('保存FTP服务器配置')
        ftp_button.clicked.connect(self.saveFtpConfigure)
        ftp_layout.addWidget(ftp_button)

        #ftp_layout.se("background-color: blue;")

        return ftp_layout

    def saveFtpConfigure(self):
        print("Start to save ftp server configuration")
        self.conf.ftp_address = self.ftp_address_line.text()
        self.conf.ftp_user    = self.ftp_user_line.text()
        self.conf.ftp_passwd  = self.ftp_passwd_line.text()
        self.conf.update_ftp_configure()
        #msg_box = QMessageBox(self)
        #msg_box.setWindowTitle("提示")
        #msg_box.setText("保存FTP服务器配置成功")
        #msg_box.setStandardButtons(QMessageBox.Ok)
        #msg_box.button(QMessageBox.Ok).animateClick(2000)
        #msg_box.exec_()
        self.t.show_message("保存FTP服务器配置成功")

    def show_message_diaglog(self, msg):
        """镜像下载完成后的置顶提示弹窗（由后台监控线程经 Qt 信号投递到主线程触发）。
        自动升级开启(conf.auto-upgrade): 调用 rdemp.get_own_machines 获取当前占用设备,
        以 machinename 填充设备下拉框; 自动升级关闭: 不获取, 设备栏置灰。
        不打印镜像路径。
        """
        if not hasattr(self, "msg_box"):
            print("Image传输已完成")     # 不打印镜像路径
            return
        conf = getattr(self, "conf", None)
        auto = bool(conf.auto_upgrade) if conf else False
        machines = self._fetch_own_machines() if auto else []
        self.msg_box.refresh_auto_upgrade()   # 自动升级开关数据取自 auto-upgrade 配置
        self.msg_box.populate_devices(machines)
        result = self.msg_box.exec_()         # 模态弹出, 返回确认升级(Accepted)或取消升级(Rejected)
        if result == QDialog.Accepted:
            self._on_confirm_upgrade(msg)
        else:
            print("取消升级")                 # 不打印镜像路径

    def _fetch_own_machines(self):
        """获取当前占用设备(登录 → get_own_machines → 退出登录)；失败返回空列表"""
        conf = getattr(self, "conf", None)
        machines = []
        try:
            rdemp.login(conf=conf)
            machines = rdemp.get_own_machines(conf=conf)
        except Exception as e:
            machines = []
            print("获取占用设备失败(镜像升级):", e)
        finally:
            try:
                rdemp.logout(conf=conf)
            except Exception:
                pass
        return machines

    def _on_confirm_upgrade(self, msg):
        """确认升级: 记录所选设备/自动升级状态, 并用所选 BMC 发起镜像上传与升级。
        上传在后台守护线程执行(大镜像耗时, 避免阻塞界面), 不打印镜像路径。"""
        device = self.msg_box.selected_device()
        auto = self.msg_box.auto_upgrade_checked()
        dname = "未选择设备"
        if device:
            dname = str(device.get("machinename") or device.get("name") or dname)
        ip, user, passwd = self.msg_box.selected_bmc_info()
        image_path = self._locate_image(msg)
        self.last_upgrade_choice = {
            "image": msg,
            "image_path": image_path,
            "device": device,
            "auto_upgrade": auto,
        }
        print("确认升级: 设备=%s 自动升级=%s" % (
            dname,
            "开" if auto else "关"))
        if not ip:
            print("升级: 未获取到 BMC 地址, 跳过镜像上传")
            return
        if not image_path:
            print("升级: 镜像本地文件不存在, 跳过镜像上传")
            return
        # 每次新升级都重置“完成提示已弹出”标记, 并清零两条进度条,
        # 保证上一次升级结束(提示框已隐藏、进度已归零)后, 本次/后续升级的
        # “升级进度达10%→隐藏提示框→弹出完成提示→进度重置为0”逻辑能再次正常触发。
        self._upgrade_complete_shown = False
        self.upgrade_toast.set_upload_progress(0)
        self.upgrade_toast.set_upgrade_progress(0)
        t = threading.Thread(
            target=self._run_upgrade_worker,
            args=(ip, user, passwd, image_path, self.upgrade_sig),
            name="BMCUpgrade", daemon=True)
        self._upgrade_thread = t
        t.start()

    def _run_upgrade_worker(self, ip, user, passwd, image_path, sig):
        """后台升级线程: 上传镜像 → SimpleUpdate 开始升级 → 每2s轮询升级进度;
        通过 sig 信号把阶段/进度投递回主线程, 更新右下角提示框(不打印镜像路径)。"""
        try:
            task_id = upgrade.upgrade_image(
                ip, user, passwd, image_path,
                stage_cb=lambda s: sig.stage.emit("升级中" if s == "upgrading" else "上传固件中"),
                upload_cb=lambda p: sig.percent.emit(int(p)),
                upgrade_cb=lambda p: sig.upgrade_percent.emit(int(p)))
            print("镜像升级完成")     # 不打印镜像路径
            sig.stage.emit("升级完成")
            sig.percent.emit(100)
            sig.upgrade_percent.emit(100)
        except upgrade.UpgradeError as e:
            print("镜像升级失败: %s" % e)
            if getattr(e, "body", None):
                print("  响应体: %s" % e.body)
            sig.error.emit(self._format_upgrade_error(e))
            sig.stage.emit("升级失败")
        except Exception as e:
            print("镜像升级异常: %s" % e)
            sig.error.emit("镜像升级异常: %s" % e)
            sig.stage.emit("升级失败")

    def _on_upgrade_stage(self, stage):
        """主线程槽: 仅更新右下角提示框描述与显隐(上传/升级中显示, 完成/失败延时自动隐藏)。
        “升级完成，请等待BMC重启”弹窗只在升级进度达到10%时由 _on_upgrade_upgrade_percent 弹出,
        这里不再兜底弹窗 —— 否则任务提前被判定结束(进度可能仍为0/很低)时会误报升级成功。"""
        toast = self.upgrade_toast
        toast.set_stage(stage)
        if stage in ("上传固件中", "升级中"):
            toast.show_toast()
        elif "失败" in stage or "完成" in stage:
            QTimer.singleShot(5000, toast.hide_toast)

    def _show_upgrade_complete_dialog(self):
        """升级完成置顶弹窗: 模态显示在最上层, 提示等待 BMC 重启"""
        dlg = UpgradeCompleteDialog(self)
        dlg.exec_()

    def _on_upgrade_percent(self, value):
        """主线程槽: 刷新右下角提示框固件上传进度条"""
        self.upgrade_toast.set_upload_progress(value)

    def _on_upgrade_upgrade_percent(self, value):
        """主线程槽: 刷新右下角提示框固件刷写进度条。
        升级(刷写)进度首次达到 10% 即视为升级完成: 隐藏右下角升级提示框,
        把上传固件进度与升级进度重置为 0, 并弹出“升级完成，请等待BMC重启”置顶提示。"""
        self.upgrade_toast.set_upgrade_progress(value)
        if not self._upgrade_complete_shown and value >= 100:
            self._upgrade_complete_shown = True
            self.upgrade_toast.hide_toast()                  # 升级提示框消失
            self.upgrade_toast.set_upload_progress(0)        # 重置上传固件进度为 0
            self.upgrade_toast.set_upgrade_progress(0)       # 重置升级进度为 0
            self._show_upgrade_complete_dialog()             # 弹出完成提示

    def _on_upgrade_error(self, detail):
        """主线程槽: 固件上传/升级失败 → 置顶模态弹窗, 提示“升级失败”并展示失败响应数据"""
        dlg = UpgradeFailedDialog(detail or "升级失败", self)
        dlg.exec_()

    @staticmethod
    def _format_upgrade_error(e):
        """把升级/上传异常整理成可读失败详情: 错误信息 + HTTP 状态 + BMC 响应数据"""
        msg = str(e)
        status = getattr(e, "status", None)
        body = getattr(e, "body", None)
        if status:
            msg += "\nHTTP 状态: %s" % status
        if body:
            msg += "\n响应数据:\n%s" % body
        return msg

    def _locate_image(self, name_or_path):
        """还原可上传的本地镜像文件: 传入本地路径且存在则直接使用;
        否则视为远端镜像名, 在镜像存储目录(storage-image-path)下按文件名查找。"""
        if name_or_path and os.path.isfile(name_or_path):
            return name_or_path
        conf = getattr(self, "conf", None)
        root = getattr(conf, "storage_image_path", "") if conf else ""
        fname = os.path.basename((name_or_path or "").replace("\\", "/")).strip()
        if not (root and fname):
            return None
        root = root.replace("\\", "/")
        for base, _, files in os.walk(root):
            if fname in files:
                return os.path.join(base, fname)
        return None


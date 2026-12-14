from PyQt5.QtWidgets import QWidget, QLabel, QVBoxLayout, QGraphicsOpacityEffect, QProgressBar
from PyQt5.QtCore import Qt, QTimer, QPropertyAnimation, pyqtProperty
from PyQt5.QtGui import QFont, QGuiApplication

class Toast(QWidget):
    """带渐变效果的 Toast"""
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.init_ui()
        
    def init_ui(self):
        # 设置窗口属性
        self.setWindowFlags(
            Qt.FramelessWindowHint |
            Qt.ToolTip |
            Qt.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        
        # 创建标签
        self.label = QLabel(self)
        self.label.setFont(QFont("微软雅黑", 10))
        self.label.setStyleSheet("""
            QLabel {
                background-color: rgba(0, 0, 0, 200);
                color: white;
                padding: 8px 15px;
                border-radius: 15px;
            }
        """)
        self.label.setAlignment(Qt.AlignCenter)
        
        # 创建布局
        layout = QVBoxLayout()
        layout.addWidget(self.label)
        layout.setContentsMargins(0, 0, 0, 0)
        self.setLayout(layout)
        
        # 设置透明度效果
        self.opacity_effect = QGraphicsOpacityEffect()
        self.setGraphicsEffect(self.opacity_effect)
        
        # 创建动画
        self.animation = QPropertyAnimation(self.opacity_effect, b"opacity")
        self.animation.setDuration(300)
        
    def show_message(self, message, duration=2500):
        """显示消息"""
        self.label.setText(message)
        self.label.adjustSize()
        self.adjustSize()
        
        # 定位
        if self.parent():
            parent_geo = self.parent().geometry()
            self.move(
                parent_geo.x() + (parent_geo.width() - self.width()) // 2,
                parent_geo.y() + parent_geo.height() - self.height() - 50
            )
        
        # 淡入
        self.animation.setStartValue(0)
        self.animation.setEndValue(1)
        self.animation.start()
        
        self.show()
        
        # 淡出
        QTimer.singleShot(duration, self.fade_out)
    
    def fade_out(self):
        self.animation.setStartValue(1)
        self.animation.setEndValue(0)
        self.animation.finished.connect(self.hide_toast)
        self.animation.start()
    
    def hide_toast(self):
        self.hide()
        self.animation.finished.disconnect()


class ProgressToast(QWidget):
    """桌面右下角的升级进度提示框。

    无边框置顶、半透明圆角深色面板; 含两段进度区(自上而下):
        第一段 = 固件上传(描述 + 上传进度条);
        第二段 = 固件刷写(描述 + 刷写进度条, 上传完成后才出现)。
    set_stage() 按阶段切换: “上传固件中”只显示第一段; “升级中”时第一段标题变“固件上传完成”
    (上传进度条停在最后数值)、下方出现第二段“固件刷写中”;
    set_upload_progress()/set_upgrade_progress() 分别刷新两条进度。
    定位在可用屏幕的右下角, 用于镜像上传/升级期间给用户可见的实时反馈。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.FramelessWindowHint |
            Qt.ToolTip |
            Qt.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedWidth(460)

        panel = QWidget(self)
        panel.setObjectName("progressPanel")
        panel.setStyleSheet("""
            QWidget#progressPanel {
                background-color: rgba(32, 34, 40, 235);
                border-radius: 12px;
            }
            QLabel {
                color: white;
                background: transparent;
                font-size: 20px;
                font-weight: bold;
            }
            QProgressBar {
                background-color: rgba(255, 255, 255, 35);
                border: none;
                border-radius: 11px;
                height: 24px;
                text-align: center;
                color: white;
                font-size: 13px;
            }
            QProgressBar::chunk {
                background-color: #4caf50;
                border-radius: 6px;
            }
        """)

        # 第一段: 固件上传(描述 + 上传进度条)
        self.upload_title = QLabel("上传固件中")
        self.upload_title.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.upload_bar = QProgressBar()
        self.upload_bar.setRange(0, 100)
        self.upload_bar.setValue(0)

        # 第二段: 固件刷写(描述 + 刷写进度条; 默认隐藏, 上传完成后才显示)
        self.upgrade_title = QLabel("固件刷写中")
        self.upgrade_title.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.upgrade_bar = QProgressBar()
        self.upgrade_bar.setRange(0, 100)
        self.upgrade_bar.setValue(0)
        self.upgrade_title.hide()
        self.upgrade_bar.hide()

        inner = QVBoxLayout(panel)
        inner.addWidget(self.upload_title)
        inner.addWidget(self.upload_bar)
        inner.addWidget(self.upgrade_title)
        inner.addWidget(self.upgrade_bar)
        inner.setContentsMargins(16, 12, 16, 14)
        inner.setSpacing(8)

        outer = QVBoxLayout(self)
        outer.addWidget(panel)
        outer.setContentsMargins(0, 0, 0, 0)
        self.setLayout(outer)

    def set_stage(self, stage):
        """按阶段切换两段进度区的标题与显隐。
        - "上传固件中": 仅显示第一段(上传);
        - "升级中":     第一段标题变“固件上传完成”(上传进度条停在最后数值, 上移), 下方出现第二段“固件刷写中”;
        - "升级完成":   两段都完成, 刷写进度条置满;
        - "升级失败":   按失败时所在阶段标记失败。
        """
        if stage == "上传固件中":
            self.upload_title.setText("上传固件中")
            self.upgrade_title.hide()
            self.upgrade_bar.hide()
        elif stage == "升级中":
            self.upload_title.setText("固件上传完成")
            self.upgrade_title.setText("固件刷写中")
            self.upgrade_title.show()
            self.upgrade_bar.show()
        elif stage == "升级完成":
            self.upload_title.setText("固件上传完成")
            self.upgrade_title.setText("固件刷写完成")
            self.upgrade_bar.setValue(100)
            self.upgrade_title.show()
            self.upgrade_bar.show()
        elif stage == "升级失败":
            # 失败发生在上传阶段则只标记第一段; 已进入刷写阶段则标记第二段
            if self.upgrade_bar.isHidden():
                self.upload_title.setText("上传固件失败")
            else:
                self.upgrade_title.setText("固件刷写失败")
        self.adjustSize()

    def set_upload_progress(self, value):
        """刷新固件上传进度条(0-100, 越界自动收敛)"""
        self.upload_bar.setValue(int(max(0, min(100, value))))
        self.adjustSize()

    def set_upgrade_progress(self, value):
        """刷新固件刷写进度条(0-100, 越界自动收敛)"""
        self.upgrade_bar.setValue(int(max(0, min(100, value))))
        self.adjustSize()

    def show_toast(self):
        """定位到桌面右下角并置顶显示"""
        self._move_bottom_right()
        self.show()
        self.raise_()
        self.activateWindow()

    def hide_toast(self):
        """隐藏提示框(可安全重复调用)"""
        self.hide()

    def _move_bottom_right(self):
        margin = 20
        geo = QGuiApplication.primaryScreen().availableGeometry()
        self.adjustSize()
        self.move(geo.right() - self.width() - margin,
                  geo.bottom() - self.height() - margin)
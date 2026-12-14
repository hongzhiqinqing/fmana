from PyQt5.QtWidgets import QWidget, QLabel, QVBoxLayout, QGraphicsOpacityEffect
from PyQt5.QtCore import Qt, QTimer, QPropertyAnimation, pyqtProperty
from PyQt5.QtGui import QFont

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
from PyQt5.QtWidgets import QWidget, QCheckBox, QVBoxLayout
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QPalett
import sys
from PyQt5.QtWidgets import QApplicatione

class ToggleSwitch(QCheckBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet("""
            QCheckBox {
                spacing: 8px;
            }
            QCheckBox::indicator {
                width: 50px;
                height: 24px;
                border-radius: 12px;
            }
            QCheckBox::indicator:unchecked {
                background-color: #ccc;
                border: 1px solid #aaa;
            }
            QCheckBox::indicator:checked {
                background-color: #4CAF50;
                border: 1px solid #45a049;
            }
            QCheckBox::indicator:unchecked:hover {
                background-color: #ddd;
            }
            QCheckBox::indicator:checked:hover {
                background-color: #45a049;
            }
        """)

class MainWindow(QWidget):
    def __init__(self):
        super().__init__()
        layout = QVBoxLayout()
        
        # 创建滑动开关
        toggle = ToggleSwitch("开关")
        toggle.stateChanged.connect(self.on_toggle_changed)
        
        layout.addWidget(toggle)
        self.setLayout(layout)
        
    def on_toggle_changed(self, state):
        if state == Qt.Checked:
            print("开关开启")
        else:
            print("开关关闭")

if __name__ == '__main__':
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    sys.exit(app.exec_())
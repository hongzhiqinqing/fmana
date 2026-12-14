from PyQt5.QtWidgets import QApplication
from PyQt5.QtGui import QIcon
import sys
import os

import manawin


if __name__ == "__main__":
    app = QApplication(sys.argv)
    manawin._force_media_foundation()   # 停用 DirectShow → 强制 QtMultimedia 走 Media Foundation(解码 H.264)
    
    # 设置应用图标（任务栏图标）
    if getattr(sys, 'frozen', False):
        # 打包后：__file__ 在 _internal 目录
        icon_path = os.path.join(os.path.dirname(sys.executable), '_internal', 'favicon-x64.ico')
    else:
        # 开发模式
        icon_path = os.path.join(os.path.dirname(__file__), '..', 'res', 'favicon-x64.ico')
    
    if os.path.exists(icon_path):
        app.setWindowIcon(QIcon(icon_path))
    
    window = manawin.ManaWin()
    window.show()
    sys.exit(app.exec_())

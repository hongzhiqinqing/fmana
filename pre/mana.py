import sys
import os
from PyQt5.QtWidgets import QApplication,QWidget,QTextEdit,QLineEdit,QLabel,QWidgetAction
from PyQt5.QtWidgets import QHBoxLayout,QVBoxLayout,QPushButton,QFrame
from PyQt5.QtWidgets import QMessageBox,QFormLayout,QComboBox,QSplashScreen
from PyQt5.QtGui import QColor,QIcon,QTextCursor,QPixmap
from PyQt5.QtCore import QTimer,Qt,pyqtSignal,QObject
from PyQt5 import QtWidgets

import configure
import sftp
import app.src.watch as watch
import notice

class CommSignal(QObject):
    signal_1 = pyqtSignal(str)
    def __init__(self, parent=None):
        super().__init__(parent)

class Stream(QObject):
    newText = pyqtSignal(str)
    def write(self, text):
        self.newText.emit(str(text))
        QApplication.processEvents()

class ManaWin(QWidget):
    def __init__(self):
        super().__init__()
        #self.init_splash_screen()
        self.initUI()
        sys.stdout = Stream(newText=self.onUpdateEdit)
        self.sign.signal_1.connect(self.show_message_diaglog)
        self.init_msg_box()
        #self.t = notice.Toast(self)
    
    def init_splash_screen(self):
        # 创建启动画面
        splash_pix = QPixmap(os.path.join(self.init_work_path(), 'screen.jpg'))  # 启动图片路径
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
        self.msg_box = QMessageBox()
        self.msg_box.setWindowFlags(Qt.ToolTip)
        #self.msg_box.setWindowFlags(
        #    Qt.WindowStaysOnTopHint |  # 保持在最上层
        #    Qt.Dialog |                # 对话框类型
        #    Qt.FramelessWindowHint     # 可选：无边框
        #)

    def init_work_path(self):
        try:
            path = sys._MEIPASS
        except Exception:
            path = os.path.abspath(".")
        
        return path

    def onUpdateEdit(self, text):
        cursor = self.debug_console.textCursor()
        cursor.movePosition(QTextCursor.End)
        cursor.insertText(text)
        self.debug_console.setTextCursor(cursor)
        self.debug_console.ensureCursorVisible()
    
    def initUI(self):
        # 1. 设置窗口基本属性
        if getattr(sys, 'frozen', False):
            app_name = os.path.splitext(os.path.basename(sys.executable))[0]
        else:
            app_name = "FMana-dev"
        self.setWindowTitle(app_name)
        self.resize(1200, 800)  # 设置窗口大小（宽，高）
        
        # 2. 设置窗口图标（任务栏缩略图）
        icon_path = os.path.join(self.init_work_path(), 'favicon.png')
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))
        
        self.conf = configure.Conf()
        self.sign = CommSignal()
        self.work_path = self.init_work_path()
        self.ftp_path_list = sftp.load_ftp_path()
        self.watch = watch.Watch(self.conf, self.sign)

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
        self.ftp_address_line.setText(self.conf.ftp_address)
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
        self.msg_box.setWindowTitle("Image传输已完成")
        self.msg_box.setText(msg)
        self.msg_box.exec_()
        #self.msg_box.information(self, "Image传输已完成", msg, QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    
    window = ManaWin()
    #window.splash.finish(window)
    window.show()
    sys.exit(app.exec_())
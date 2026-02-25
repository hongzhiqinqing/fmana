from ftplib import FTP
import os
import time
import hashlib
import ftplib
from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QMessageBox

import configure
import storage

class Watch():
    def __init__(self, conf, sign):
        
        # 创建定时器实例
        self.timer = QTimer()
        self.timer.timeout.connect(self.ftp_watch)
        #self.timer.start(1000 * 5)

        self.watch_enable = 0
        self.watch_ftp = 0
        self.conf = conf
        self.sign = sign
        self.storage = storage.Storage()
        self.file_hashes = {}
        self.black_list = {"flash"}

    def update_watch_conf(self, conf):
        self.conf = conf
    
    def start_watch(self):
        try:
            self.watch_ftp = self.ftp_watch_connect()
        except Exception as e:
            print("Some fault exit when connect ftp session,do nothing")
            self.watch_ftp = 0
        self.timer.start(1000 * 5)
    
    def stop_watch(self):
        self.timer.stop()
        try:
            self.ftp_watch_close()
        except Exception as e:
            print("Some fault exit when close ftp session,do nothing")

    def ftp_watch(self):
        #print("Start to ftp_watch")
        if self.watch_ftp == 0:
            self.start_watch()
        try:
            self.monitor_dir(self.watch_ftp, self.conf, self.conf.ftp_watch_path)
        except ConnectionResetError as e:
            print("[WinError 10054] 远程主机强迫关闭了一个现有的连接,重新连接...")
            self.watch_ftp = self.ftp_watch_connect()
        except Exception as e:
            print("Some fault exit")
            self.stop_watch()
            self.start_watch()
    
    def monitor_dir(self, ftp, conf, paths):
        for path in ftp.nlst(paths):
            #print(f"File {path} monitor.")

            if self.ftp_file_isdir(ftp, path):
                #print(f"File {path} is dri.")
                if self.dir_in_black_list(path):
                    continue
                self.monitor_dir(ftp, conf, path)
            else:
                #print(f"File {path} is file.")
                if not self.dir_in_white_list(conf,path):
                    #print(f"continue File {path}.")
                    continue
                #print(f"scan File {path}.")
                if path not in self.file_hashes:
                    self.file_hashes[path] = self.get_file_info(ftp, path)
                else:
                    new_info = self.get_file_info(ftp, path)
                    if new_info != self.file_hashes[path]:
                        #print(f"File {path} has been modified.")
                        self.file_hashes[path] = new_info
                        dest = self.storage.rotate_storage_dir()
                        time.sleep(3)
                        
                        local_file = path.split('/')[-1] # 提取文件名
                        local_file = os.path.join(dest, local_file)
                        with open(local_file, 'wb') as f:
                            ftp.retrbinary(f'RETR {path}', f.write)
                        print(f"已下载: {path}")
                        self.sign.signal_1.emit(path)

    def dir_in_black_list(self, path):
        for black in self.black_list:
            if black in path:
                return True
            else:
                return False

    def dir_in_white_list(self, conf, path):
        exist = False
        file_mame = path.split('/')[-1]

        if file_mame in conf.image_watch:
            exist = True
        else:
            exist = False
        return exist

    def get_file_info(self, ftp, file_path):
        #print(f"File {file_path} get size.")
        #size = ftp.size(file_path)
        mtime = ftp.voidcmd(f"MDTM {file_path}")[4:].strip()
        return mtime

    def ftp_file_isdir(self, ftp, file_path):
        isdir = False
        try:
            ftp.size(file_path)
        except ftplib.error_perm:
            isdir = True
        return isdir


    def ftp_watch_close(self):
        self.watch_ftp.quit()

    def ftp_watch_connect(self):
        ftp = FTP()
        ftp.connect(self.conf.ftp_address, 21)
        ftp.login(self.conf.ftp_user, self.conf.ftp_passwd)
        return ftp

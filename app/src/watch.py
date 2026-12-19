# -*- coding: utf-8 -*-
from ftplib import FTP
import os
import time
import threading

import configure
import storage

class Watch():
    """FTP 文件变化监控。

    所有 FTP 轮询与文件下载都在后台守护线程中执行，避免阻塞主线程导致界面卡死不响应；
    检测到白名单文件变化并下载完成后，通过 sign.signal_1 通知主界面（跨线程信号由 Qt 自动投递）。
    """

    def __init__(self, conf, sign):
        self.watch_enable = 0
        self.watch_ftp = 0
        self.conf = conf
        self.sign = sign
        self.storage = storage.Storage()
        self.file_hashes = {}
        self.black_list = {"flash"}
        self._stop = threading.Event()   # 停止标记
        self._thread = None              # 后台监控线程

    def update_watch_conf(self, conf):
        old = (getattr(self.conf, "ftp_watch_path", None),
               getattr(self.conf, "image_watch", None)) if self.conf else (None, None)
        self.conf = conf
        # Storage 持有的是启动时独立创建的 Conf, 这里改为与 Watch 共享同一配置,
        # 保证“镜像保存地址/保存天数”在配置弹窗里修改后, 下载落盘立即走新目录
        try:
            self.storage.conf = conf
        except Exception:
            pass
        new = (getattr(conf, "ftp_watch_path", None),
               getattr(conf, "image_watch", None)) if conf else (None, None)
        if new != old:
            # 监控路径或白名单发生变化: 清空旧哈希。
            # 否则切回旧路径/改关键词时会漏读“切走期间新上传的包”(被当成基线吞掉);
            # 同时保证新路径第一次扫描即为干净基线。
            self.file_hashes.clear()

    def start_watch(self):
        """启动后台 FTP 监控线程（幂等：已在运行则忽略）"""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._watch_loop, name="FTPWatch", daemon=True)
        self._thread.start()

    def stop_watch(self):
        """停止监控并关闭 FTP 连接。先断开 FTP 以立即中断进行中的传输，
        再等待后台线程退出（最多 2 秒），保证调用线程不卡顿。"""
        self._stop.set()
        self._close_ftp()  # 立刻断开, 使阻塞中的 FTP 操作抛错并快速退出
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None

    def _watch_loop(self):
        """后台轮询循环：保持单个 FTP 连接，周期性扫描监控路径；连接断开自动重连。
        所有 FTP 网络操作与 time.sleep 均在子线程执行，主界面始终可响应。"""
        while not self._stop.is_set():
            if self.watch_ftp == 0:
                try:
                    self.watch_ftp = self.ftp_watch_connect()
                except Exception as e:
                    print("Some fault exit when connect ftp session,do nothing")
                    self.watch_ftp = 0
            if self.watch_ftp:
                try:
                    self.monitor_dir(self.watch_ftp, self.conf, self.conf.ftp_watch_path)
                except ConnectionResetError as e:
                    print("[WinError 10054] 远程主机强迫关闭了一个现有的连接,重新连接...")
                    self._close_ftp()
                except Exception as e:
                    print("Some fault exit when monitor, 准备重连")
                    self._close_ftp()
            # 轮询间隔 5 秒；等待期间可及时响应 Stop
            self._stop.wait(5)

    def monitor_dir(self, ftp, conf, paths):
        try:
            entries = ftp.nlst(paths)
        except Exception as e:
            # 监控根路径本身无法列表(目录不存在/无权限/路径有误) → 打印明确提示,
            # 抛给上层按“重连再试”处理, 避免静默地什么都不做
            print("FTP监控根路径无法列目录, 请检查路径是否正确: %r err=%s" % (paths, e))
            raise
        for path in entries:
            if self.ftp_file_isdir(ftp, path):
                if self.dir_in_black_list(path):
                    continue
                self.monitor_dir(ftp, conf, path)
            else:
                if not self.dir_in_white_list(conf, path):
                    continue
                if path not in self.file_hashes:
                    self.file_hashes[path] = self.get_file_info(ftp, path)
                else:
                    new_info = self.get_file_info(ftp, path)
                    if new_info != self.file_hashes[path]:
                        self.file_hashes[path] = new_info
                        dest = self.storage.rotate_storage_dir()
                        time.sleep(3)
                        local_file = path.split('/')[-1]  # 提取文件名
                        local_file = os.path.join(dest, local_file)
                        with open(local_file, 'wb') as f:
                            ftp.retrbinary(f'RETR {path}', f.write)
                        print("已下载完成")   # 不打印镜像路径
                        # 跨线程通知主界面（信号槽自动排队到主线程）; 传递本地镜像文件路径, 供上传升级使用
                        self.sign.signal_1.emit(local_file)

    def dir_in_black_list(self, path):
        for black in self.black_list:
            if black in path:
                return True
            else:
                return False

    def dir_in_white_list(self, conf, path):
        """白名单判定: 文件名按 conf.image_watch 列表中的通配规则匹配即命中。
        支持 '*' 通配符:
            *xxx         → 以 xxx 结尾 (如 *mtd.all.tar)
            xxx*         → 以 xxx 开头 (如 mtd.all.tar*)
            *xxx*        → 名字包含 xxx (如 *mtd.all.tar*)
            无 '*'        → 精确匹配 (兼容历史配置)
        列表为空视为未配置, 不匹配任何文件(白名单不生效)。"""
        file_name = path.split('/')[-1]
        watch = getattr(conf, "image_watch", None) or []
        if isinstance(watch, str):
            watch = [watch]
        for pattern in watch:
            if self._match_image_watch(file_name, str(pattern)):
                return True
        return False

    @staticmethod
    def _match_image_watch(file_name, pattern):
        """按 image-watch 单条通配规则匹配文件名(见 dir_in_white_list 说明)。"""
        pattern = pattern.strip()
        if not pattern:
            return False
        if pattern.startswith("*") and pattern.endswith("*"):
            return pattern[1:-1] in file_name
        if pattern.startswith("*"):
            return file_name.endswith(pattern[1:])
        if pattern.endswith("*"):
            return file_name.startswith(pattern[:-1])
        return file_name == pattern

    def get_file_info(self, ftp, file_path):
        mtime = ftp.voidcmd(f"MDTM {file_path}")[4:].strip()
        return mtime

    def ftp_file_isdir(self, ftp, file_path):
        """判断 path 是否为目录。

        用 NLST 判定: 目录能列出条目(空目录亦成功); 常规文件多数服务器返回 550。
        对极少数把 “NLST 文件” 返回为文件自身的服务器(如 vsftpd)做防死递归保护:
        当列表只有且等于该文件本身时, 判定为文件而不是目录。
        连接已用 TYPE I 切为二进制, 保证后续 RETR 固件不被 ASCII 转换破坏。"""
        isdir = False
        try:
            entries = ftp.nlst(file_path)
        except Exception:
            return False                        # 无法列出 → 视为文件
        if not entries:
            return True                         # 空目录
        if len(entries) == 1:
            base = file_path.split('/')[-1]
            if entries[0].split('/')[-1] == base:
                return False                    # 文件自身 → 文件(防死递归)
        return True

    def _close_ftp(self):
        """安全关闭当前 FTP 连接（连接不存在时忽略）"""
        if self.watch_ftp:
            try:
                self.watch_ftp.quit()
            except Exception as e:
                print("Some fault exit when close ftp session,do nothing")
            self.watch_ftp = 0

    def ftp_watch_close(self):
        # 保留兼容接口
        self._close_ftp()

    def ftp_watch_connect(self):
        ftp = FTP()
        ftp.connect(self.conf.ftp_address, 21)
        ftp.login(self.conf.ftp_user, self.conf.ftp_passwd)
        # 切换二进制模式: 部分 FTP 服务器在默认 ASCII 模式拒绝 SIZE/LIST
        # (如 550 SIZE not allowed in ASCII mode), 会把文件误判为“目录”导致
        # 无法检测固件更新; 且固件为二进制, ASCII 传输可能破坏文件内容
        try:
            ftp.voidcmd("TYPE I")
        except Exception as e:
            print("Some fault exit when set TYPE I, do nothing")
        return ftp

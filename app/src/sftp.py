from ftplib import FTP
import configure

# 默认 FTP 信息（读取配置文件失败时兜底使用）
DEFAULT_FTP = {
    "address": "10.2.110.15",
    "user": "bmc-image",
    "passwd": "ncbmc@123456",
}


def ftp_connect(timeout=3):
    """按配置文件中的 FTP 信息连接；读不到时用默认地址兜底。带超时防卡死"""
    try:
        conf = configure.Conf()
        address = conf.ftp_address or DEFAULT_FTP["address"]
        user = conf.ftp_user or DEFAULT_FTP["user"]
        passwd = conf.ftp_passwd or DEFAULT_FTP["passwd"]
    except Exception:
        address = DEFAULT_FTP["address"]
        user = DEFAULT_FTP["user"]
        passwd = DEFAULT_FTP["passwd"]

    ftp = FTP()
    ftp.connect(address, 21, timeout=timeout)
    ftp.login(user, passwd)
    return ftp


def ftp_close(ftp):
    try:
        ftp.quit()
    except Exception:
        pass


def load_ftp_path():
    """拉取 FTP 根目录下的路径列表（首项为空串）；连接失败时回退到配置文件 ftp-watch-path 的路径"""
    fallback = [""]
    try:
        conf = configure.Conf()
        watch = (getattr(conf, "ftp_watch_path", None) or "").strip()
        if watch:
            fallback.append(watch)
    except Exception:
        pass

    # 去重（保持顺序）
    seen = set()
    unique_fallback = []
    for item in fallback:
        if item not in seen:
            seen.add(item)
            unique_fallback.append(item)

    try:
        ftp = ftp_connect()
        path_list = [""]
        for path in ftp.nlst("/"):
            if path not in path_list:
                path_list.append(path)
        ftp_close(ftp)
        return path_list
    except Exception as e:
        print("加载FTP路径失败，使用本地已配置路径:", e)
        return unique_fallback

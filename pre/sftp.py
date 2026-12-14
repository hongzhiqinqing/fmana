from ftplib import FTP
import os
import time
import hashlib
import ftplib

import configure
import app.src.storage as storage

ftp_address = "10.2.110.15"
ftp_user = "bmc-image"
ftp_passwd = "ncbmc@123456"


path = '/katio'
file_hashes = {}
black_list = {"flash"}

def dir_in_black_list(path):
    for black in black_list:
        if black in path:
            return True
        else:
            return False

def dir_in_white_list(conf, path):
    exist = False
    file_mame = path.split('/')[-1]

    for watch in conf["image-watch"]:
        if file_mame in watch["watch-file"]:
            exist = True
            break
        else:
            exist = False
    return exist

def get_file_info(ftp, file_path):
    #print(f"File {file_path} get size.")
    #size = ftp.size(file_path)
    mtime = ftp.voidcmd(f"MDTM {file_path}")[4:].strip()
    return mtime

def ftp_file_isdir(ftp, file_path):
    isdir = False
    try:
        ftp.size(file_path)
    except ftplib.error_perm:
        isdir = True
    return isdir


def ftp_close(ftp):
    ftp.quit()

def ftp_connect():
    ftp = FTP()
    ftp.connect(ftp_address, 21)
    ftp.login(ftp_user, ftp_passwd)
    return ftp

def monitor_dir(ftp, conf, paths):
    for path in ftp.nlst(paths):
        #print(f"File {path} monitor.")

        if ftp_file_isdir(ftp, path):
            #print(f"File {path} is dri.")
            if dir_in_black_list(path):
                continue
            monitor_dir(ftp, conf, path)
        else:
            #print(f"File {path} is file.")
            if not dir_in_white_list(conf,path):
                #print(f"continue File {path}.")
                continue
            #print(f"scan File {path}.")
            if path not in file_hashes:
                file_hashes[path] = get_file_info(ftp, path)
            else:
                new_info = get_file_info(ftp, path)
                if new_info != file_hashes[path]:
                    print(f"File {path} has been modified.")
                    file_hashes[path] = new_info
                    dest = storage.rotate_storage_dir()
                    time.sleep(3)
                    
                    local_file = path.split('/')[-1] # 提取文件名
                    local_file = os.path.join(dest, local_file)
                    with open(local_file, 'wb') as f:
                        ftp.retrbinary(f'RETR {path}', f.write)
                    print(f"已下载: {path}")


def main():
    conf = configure.Conf()
    ftp = ftp_connect()

    while True:
        monitor_dir(ftp, conf.json, paths)
        time.sleep(5)
    
    return

def load_ftp_path():
    path_list = []
    path_list.append("")
    ftp = ftp_connect()
    for path in ftp.nlst("/"):
        path_list.append(path)

    ftp_close(ftp)
    path_list.sort()
    return path_list

#if __name__ == "__main__":
##    try:
#        main()
##    except KeyboardInterrupt:
 #      ftp_close(ftp)
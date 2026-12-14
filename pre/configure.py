import json
import sys
import os

class Conf:
    def __init__(self):
        self.conf_path = self.init_conf_path()
        self.json = self.load_configure()
        self.parse_configure()
    
    def init_conf_path(self):
        try:
            path = sys._MEIPASS
        except Exception:
            path = os.path.abspath(".")
        
        return os.path.join(path, "conf.json")

    def load_configure(self):
        # 打开并读取JSON文件
        with open(self.conf_path, 'r') as file:
            data = json.load(file)

        # 输出数据
        print(data)
        return data

    def parse_configure(self):
        self.ftp_address        = self.json["ftp-address"]
        self.ftp_user           = self.json["ftp-user"]
        self.ftp_passwd         = self.json["ftp-passwd"]
        self.ftp_watch_path     = self.json["ftp-watch-path"]

        self.storage_image_path = self.json["storage-image-path"]
        self.storage_max_perday = self.json["storage-max-perday"]
        self.storage_max_day    = self.json["storage-max-day"]
        self.image_watch        = self.json["image-watch"]

        self.auto_upgrade       = self.json["auto-upgrade"]
        self.RD_address         = self.json["RD-address"]
        self.RD_port            = self.json["RD-port"]
        self.RD_user            = self.json["RD-user"]
        self.RD_passwd          = self.json["RD-passwd"]

    def update_ftp_configure(self):
        self.json["ftp-address"] = self.ftp_address
        self.json["ftp-user"] = self.ftp_user
        self.json["ftp-passwd"] = self.ftp_passwd
        self.update_json_to_file()

    def update_scan_configure(self):
        self.json["ftp-watch-path"] = self.ftp_watch_path
        self.json["storage-image-path"] = self.storage_image_path
        self.json["storage-max-perday"] = self.storage_max_perday
        self.json["storage-max-day"] = self.storage_max_day
        self.update_json_to_file()

    def update_json_to_file(self):
        with open(self.conf_path, 'w', encoding='utf-8') as f:
            json.dump(self.json, f, ensure_ascii=False, indent=4)

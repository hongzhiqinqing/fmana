import json
import sys
import os


def CONF_HEX_DEFAULT(value, default):
    """校验十六进制颜色字符串(#RRGGBB): 合法返回原值(大写), 非法返回默认值。"""
    if isinstance(value, str):
        s = value.strip()
        if len(s) == 7 and s[0] == '#':
            try:
                int(s[1:], 16)
                return s.upper()
            except ValueError:
                pass
    return default

class Conf:
    def __init__(self):
        self.conf_path = self.init_conf_path()
        self.json = self.load_configure()
        self.parse_configure()
    
    def init_conf_path(self):
        candidates = []
        # 打包模式：PyInstaller 资源目录（_internal）
        try:
            candidates.append(os.path.join(sys._MEIPASS, "conf.json"))
        except Exception:
            pass
        # 开发模式：相对本文件定位到 app/cfg/conf.json
        candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cfg", "conf.json"))
        # 当前工作目录
        candidates.append(os.path.join(os.path.abspath("."), "conf.json"))

        for path in candidates:
            if os.path.exists(path):
                return path
        # 都找不到时返回第一个候选（由 load_configure 自动创建默认配置）
        return candidates[0]

    def load_configure(self):
        # 配置文件不存在时自动创建一份默认配置
        if not os.path.exists(self.conf_path):
            default = {
                "ftp-address": "",
                "ftp-user": "",
                "ftp-passwd": "",
                "ftp-watch-path": "",
                "storage-image-path": "",
                "storage-max-perday": "5",
                "storage-max-day": "3",
                "image-watch": [],
                "wallpaper-index": 1,
                "wallpaper-name": "",
                "wallpaper-fallback": "",
                "wave-pos": [],
                "wave-size": 560,
                "wave-style": "heartbeat",
                "wave-outer-color": "#8CC8FF",
                "wave-inner-color": "#78B9F5",
                "wave-text-color": "#FFFFFF",
                "render-mode": "gpu",
                "auto-upgrade": True,
                "RD-address": "",
                "RD-port": "",
                "RD-user": "",
                "RD-passwd": "",
                "sign-server": [],
            }
            with open(self.conf_path, 'w', encoding='utf-8') as f:
                json.dump(default, f, ensure_ascii=False, indent=4)

        # 打开并读取JSON文件
        with open(self.conf_path, 'r', encoding='utf-8') as file:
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
        # 镜像白名单(image-watch): 精确文件名列表, 仅监控列表中列出的文件
        image_watch = self.json.get("image-watch")
        if image_watch is None:
            # 兼容历史 image-keywork 字段(单个文件名关键词)
            legacy = self.json.get("image-keywork")
            image_watch = [legacy] if legacy else []
        if isinstance(image_watch, str):
            image_watch = [image_watch]
        elif not isinstance(image_watch, (list, tuple)):
            image_watch = []
        self.image_watch = [str(x).strip() for x in image_watch if str(x).strip()]

        # 个性化壁纸序号(wallpaper-index): 记录用户当前选中的壁纸, 重启后恢复
        try:
            self.wallpaper_index = int(self.json.get("wallpaper-index", 1) or 1)
        except (TypeError, ValueError):
            self.wallpaper_index = 1
        if self.wallpaper_index < 1:
            self.wallpaper_index = 1

        # 个性化壁纸文件名(wallpaper-name): 增删壁纸后序号会按修改时间错位, 文件名不会变,
        # 因此额外按文件名记录所选壁纸, 重启后优先按它恢复, 避免“选中的jpg被换成别的/黑屏”。
        try:
            self.wallpaper_name = str(self.json.get("wallpaper-name", "") or "").strip()
        except Exception:
            self.wallpaper_name = ""

        # 兜底静态图文件名(wallpaper-fallback): 最近一次能正常显示的静态图。视频壁纸在
        # 解码/播放/失败回退期间用它垫底, 保证重启与切换都不黑屏。
        try:
            self.wallpaper_fallback = str(self.json.get("wallpaper-fallback", "") or "").strip()
        except Exception:
            self.wallpaper_fallback = ""

        # 心跳“开始监控”圆的位置(wave-pos): 拖动后保存 [x, y], 重启后恢复
        self.wave_pos = self.json.get("wave-pos", [])

        # 心跳“开始监控”圆的大小(wave-size): 拖大小后保存边长, 重启后恢复(最小 400)
        try:
            self.wave_size = int(self.json.get("wave-size", 560) or 560)
        except (TypeError, ValueError):
            self.wave_size = 560

        # 心跳“开始监控”样式与配色(wave-style / wave-outer-color / wave-inner-color /
        # wave-text-color): 个性化弹窗里可调, 重启后恢复。样式可选 heartbeat(心跳)/ snowflake(雪花),
        # 配色为外圈/内圈/文字三色(十六进制 #RRGGBB)。取不到或非法时回退默认蓝白。
        _style = str(self.json.get("wave-style", "heartbeat") or "heartbeat").strip().lower()
        if _style not in ("heartbeat", "snowflake"):
            _style = "heartbeat"
        self.wave_style       = _style
        self.wave_outer_color = CONF_HEX_DEFAULT(self.json.get("wave-outer-color"), "#8CC8FF")
        self.wave_inner_color = CONF_HEX_DEFAULT(self.json.get("wave-inner-color"), "#78B9F5")
        self.wave_text_color  = CONF_HEX_DEFAULT(self.json.get("wave-text-color"), "#FFFFFF")

        # 视频壁纸渲染模式(render-mode): gpu=GPU渲染(QtMultimedia 硬件解码, 默认),
        # cpu=CPU渲染(OpenCV 软件渲染)。非法值回退 gpu —— 默认不开启 CPU 渲染。
        _render = str(self.json.get("render-mode", "gpu") or "gpu").strip().lower()
        if _render not in ("gpu", "cpu"):
            _render = "gpu"
        self.render_mode = _render

        self.auto_upgrade       = self.json["auto-upgrade"]
        self.RD_address         = self.json["RD-address"]
        self.RD_port            = self.json.get("RD-port", "")
        self.RD_user            = self.json["RD-user"]
        self.RD_passwd          = self.json["RD-passwd"]
        
        # 解析签名服务器配置
        self.sign_server = self.json.get("sign-server", [])

    def update_ftp_configure(self):
        self.json["ftp-address"] = self.ftp_address
        self.json["ftp-user"] = self.ftp_user
        self.json["ftp-passwd"] = self.ftp_passwd
        self.update_json_to_file()

    def update_rd_configure(self):
        """E&D EMP 配置（自动升级/服务器地址/端口/用户/密码）"""
        self.json["auto-upgrade"] = self.auto_upgrade
        self.json["RD-address"] = self.RD_address
        self.json["RD-port"] = self.RD_port
        self.json["RD-user"] = self.RD_user
        self.json["RD-passwd"] = self.RD_passwd
        self.update_json_to_file()

    def update_scan_configure(self):
        self.json["ftp-watch-path"] = self.ftp_watch_path
        self.json["storage-image-path"] = self.storage_image_path
        self.json["storage-max-perday"] = self.storage_max_perday
        self.json["storage-max-day"] = self.storage_max_day
        self.json["image-watch"] = self.image_watch
        self.update_json_to_file()

    def update_wallpaper_configure(self):
        """更新个性化壁纸(序号 + 文件名 + 兜底静态图): 选中壁纸时落盘, 重启后恢复。
        同时保存 wallpaper-index(兼容旧逻辑)、wallpaper-name(按文件名稳定恢复)与
        wallpaper-fallback(最近一张能正常显示的静态图, 视频壁纸期间垫底防黑屏)。"""
        self.json["wallpaper-index"] = self.wallpaper_index
        self.json["wallpaper-name"] = str(getattr(self, "wallpaper_name", "") or "")
        self.json["wallpaper-fallback"] = str(getattr(self, "wallpaper_fallback", "") or "")
        self.update_json_to_file()

    def update_wave_pos_configure(self):
        """更新心跳“开始监控”圆的位置与大小(wave-pos / wave-size): 移动/调大小结束后落盘"""
        self.json["wave-pos"] = self.wave_pos
        self.json["wave-size"] = self.wave_size
        self.update_json_to_file()

    def update_wave_style_configure(self):
        """更新心跳“开始监控”的样式与配色(wave-style / wave-outer-color /
        wave-inner-color / wave-text-color): 个性化弹窗里调整后落盘, 重启后恢复。"""
        self.json["wave-style"]      = str(getattr(self, "wave_style", "heartbeat") or "heartbeat")
        self.json["wave-outer-color"] = str(getattr(self, "wave_outer_color", "#8CC8FF") or "#8CC8FF")
        self.json["wave-inner-color"] = str(getattr(self, "wave_inner_color", "#78B9F5") or "#78B9F5")
        self.json["wave-text-color"]  = str(getattr(self, "wave_text_color", "#FFFFFF") or "#FFFFFF")
        self.update_json_to_file()

    def update_render_mode_configure(self):
        """更新视频壁纸渲染模式(render-mode: gpu/cpu): 个性化弹窗里切换后落盘, 重启后恢复。"""
        val = str(getattr(self, "render_mode", "gpu") or "gpu").strip().lower()
        if val not in ("gpu", "cpu"):
            val = "gpu"
        self.render_mode = val
        self.json["render-mode"] = val
        self.update_json_to_file()

    def update_sign_server_configure(self):
        """更新签名服务器配置"""
        self.json["sign-server"] = self.sign_server
        self.update_json_to_file()

    def update_json_to_file(self):
        with open(self.conf_path, 'w', encoding='utf-8') as f:
            json.dump(self.json, f, ensure_ascii=False, indent=4)


class IpmiConf:
    """IPMI 配置文件(ipmi.json)解析与写入。
    文件结构：
        customize : [ {"name": "名称", "cid": "<raw命令>", "user": "...", "passwd": "..."} ]  定制IPMI命令列表
        commandline: [ {"desc": "描述", "raw": "原始命令"} ]                                  命令行快捷指令列表
    """

    def __init__(self):
        self.conf_path = self.init_conf_path()
        self.json = self.load_configure()
        self.parse_configure()

    def init_conf_path(self):
        candidates = []
        # 打包模式：PyInstaller 资源目录（_internal）
        try:
            candidates.append(os.path.join(sys._MEIPASS, "ipmi.json"))
        except Exception:
            pass
        # 开发模式：相对本文件定位到 app/cfg/ipmi.json
        candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cfg", "ipmi.json"))
        # 当前工作目录
        candidates.append(os.path.join(os.path.abspath("."), "ipmi.json"))

        for path in candidates:
            if os.path.exists(path):
                return path
        # 都找不到时返回第一个候选（由 load_configure 自动创建默认配置）
        return candidates[0]

    def load_configure(self):
        # 配置文件不存在时自动创建一份默认配置
        if not os.path.exists(self.conf_path):
            default = {
                "customize": [
                    {
                        "name": "百度NC",
                        "cid": "B0X",
                        "user": "ADMIN",
                        "passwd": "ADMIN",
                    }
                ],
                "commandline": [
                    {
                        "desc": "恢复出厂",
                        "raw": "",
                    }
                ],
            }
            with open(self.conf_path, 'w', encoding='utf-8') as f:
                json.dump(default, f, ensure_ascii=False, indent=4)

        # 打开并读取JSON文件
        with open(self.conf_path, 'r', encoding='utf-8') as file:
            data = json.load(file)

        # 输出数据
        print(data)
        return data

    def parse_configure(self):
        # 解析定制IPMI命令列表
        self.customize = self.json.get("customize", [])
        # 解析命令行快捷指令列表
        self.commandline = self.json.get("commandline", [])

    def update_customize_configure(self):
        """写入定制IPMI命令列表"""
        self.json["customize"] = self.customize
        self.update_json_to_file()

    def update_commandline_configure(self):
        """写入命令行快捷指令列表"""
        self.json["commandline"] = self.commandline
        self.update_json_to_file()

    def update_json_to_file(self):
        with open(self.conf_path, 'w', encoding='utf-8') as f:
            json.dump(self.json, f, ensure_ascii=False, indent=4)

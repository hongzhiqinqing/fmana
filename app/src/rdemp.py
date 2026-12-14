# -*- coding: utf-8 -*-
"""R&D EMP(RDM) 登录模块。

登录接口:
    POST http://<RD-address>:<RD-port>/api/bmc/rdm/auth/login
    body(JSON): {"username": "...", "password": "..."}

地址与端口“从 RD 里取”: 取自 app/cfg/conf.json 的 RD-address / RD-port
(当前即 10.32.129.210:3200); 登录账号口令未显式指定时优先取 conf 的
RD-user / RD-passwd, 两者均为空时回退 RDM 固定账号 katio_feng / 123456。

返回服务器解析后的 JSON(通常含 token / data), 供后续 RDM 请求使用;
网络/HTTP/JSON 解析异常统一抛 RdmError。
"""
import base64
import json
import ssl
import urllib.error
import urllib.request

import configure

LOGIN_ENDPOINT = "/api/bmc/rdm/auth/login"
PROFILE_ENDPOINT = "/api/bmc/rdm/user/profile"
MACHINE_FILTER_ENDPOINT = "/api/bmc/rdm/machine/filter"
LOGOUT_ENDPOINT = "/api/bmc/rdm/auth/logout"
SAVE_CONFIGURATION_PATH = "/redfish/v1/UpdateService/Actions/UpdateService.SaveConfiguration"

# BMC “保留配置”开关上报的配置项清单: 开启时将整份清单原样下发; 关闭时下发改空列表
SAVE_CONFIGURATION_ITEMS = ["Snmp", "User", "Network", "Ntp", "Sel", "AuditLog", "Bios"]

# RDM 登录账号口令(固定默认值)
DEFAULT_USERNAME = "katio_feng"
DEFAULT_PASSWORD = "123456"

# RD 配置缺失时的兜底地址/端口
_DEFAULT_ADDRESS = "10.32.129.210"
_DEFAULT_PORT = "3200"

# 登录后缓存的认证 token 与“占用设备”列表(仅内存, 不落盘)
_token = None
own_machines = []


class RdmError(Exception):
    """RDM 登录/请求异常(含 HTTP 状态码与响应内容)"""

    def __init__(self, message, status=None, body=None):
        super().__init__(message)
        self.status = status
        self.body = body


def rdm_base_url(conf=None):
    """由 RD 配置拼出 http://<address>:<port>; 缺省时回退到默认 RDM 地址"""
    if conf is None:
        conf = configure.Conf()
    address = (getattr(conf, "RD_address", "") or "").strip() or _DEFAULT_ADDRESS
    port = str(getattr(conf, "RD_port", "") or "").strip() or _DEFAULT_PORT
    return f"http://{address}:{port}"


def rdm_login_url(conf=None):
    """完整的登录接口 URL: http://<address>:<port>/api/bmc/rdm/auth/login"""
    return f"{rdm_base_url(conf)}{LOGIN_ENDPOINT}"


def login(username=None, password=None,
          conf=None, timeout=10):
    """登录 RDM, 返回解析后的 JSON 响应(通常含 token / data)。

    参数:
        username / password: 登录账号口令; 传 None 时自动取 conf 的 RD_user /
            RD_passwd, 若仍为空则回退固定默认账号 katio_feng / 123456
        conf: 配置对象; 服务器地址与端口取 conf.RD_address / conf.RD_port,
            账号口令取 conf.RD_user / conf.RD_passwd
        timeout: 请求超时秒数
    返回:
        服务器响应的 JSON 对象(dict / list)
    异常:
        RdmError: 网络错误、非 200、或响应非 JSON 时抛出
    """
    c = conf if conf is not None else configure.Conf()
    if not username:
        username = (getattr(c, "RD_user", "") or "").strip() or DEFAULT_USERNAME
    if not password:
        password = (getattr(c, "RD_passwd", "") or "").strip() or DEFAULT_PASSWORD
    url = rdm_login_url(c)
    payload = {"username": username, "password": password}
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "FMana/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.getcode()
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        raw = ""
        if e.fp is not None:
            try:
                raw = e.fp.read().decode("utf-8", errors="replace")
            except Exception:
                raw = ""
        raise RdmError(f"RDM 登录失败, HTTP {e.code} @ {url}", status=e.code, body=raw) from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RdmError(f"RDM 登录网络错误: {e} @ {url}") from e

    try:
        result = json.loads(raw)
    except (json.JSONDecodeError, ValueError) as e:
        raise RdmError("RDM 登录返回非 JSON", status=status, body=raw) from e

    # 登录成功后缓存 token(供 profile / machine 等接口直接使用)
    global _token
    _token = _extract_token(result)
    return result


def _extract_token(result):
    """从登录返回 JSON 中尽量提取认证 token(兼容常见字段名); 找不到时返回 None"""
    if not isinstance(result, dict):
        return None
    data = result.get("data")
    if isinstance(data, dict):
        for key in ("token", "access_token", "accessToken", "jwt", "session"):
            if data.get(key):
                return str(data[key])
    for key in ("token", "access_token", "accessToken", "jwt"):
        if result.get(key):
            return str(result[key])
    return None


def _auth_headers(token):
    return {
        "Accept": "application/json",
        "User-Agent": "FMana/1.0",
        "Authorization": "Bearer %s" % token,
    }


def _http_request_json(url, headers, method="GET", data=None, timeout=10):
    """HTTP 请求并解析 JSON(支持 GET/POST 与 body); 出错统一抛 RdmError"""
    headers = dict(headers)
    if data is not None:
        headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, headers=headers, method=method)
    if data is not None:
        req.data = data if isinstance(data, bytes) else json.dumps(data).encode("utf-8")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.getcode()
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        body = ""
        if e.fp is not None:
            try:
                body = e.fp.read().decode("utf-8", errors="replace")
            except Exception:
                body = ""
        raise RdmError("RDM 请求失败, HTTP %s @ %s" % (e.code, url),
                       status=e.code, body=body) from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RdmError("RDM 请求网络错误: %s @ %s" % (e, url)) from e
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, ValueError) as e:
        raise RdmError("RDM 请求返回非 JSON", status=status, body=raw) from e


def _http_get_json(url, headers, timeout=10):
    """GET 请求并解析 JSON"""
    return _http_request_json(url, headers, method="GET", timeout=timeout)


def _http_post_json(url, headers, data=None, timeout=10):
    """返回 POST 请求并解析 JSON(data 为 dict/bytes, 可省略(无 body))"""
    return _http_request_json(url, headers, method="POST", data=data, timeout=timeout)


def _require_token(token):
    """token 为空时回退到登录缓存的 _token, 仍为空则报未登录"""
    if token:
        return token
    if _token:
        return _token
    raise RdmError("未登录: 请先调用 login() 获取登录 token")


def get_nick_name(token=None, conf=None, timeout=10):
    """登录后获取当前用户昵称: GET /api/bmc/rdm/user/profile, 返回 data.nick_name"""
    t = _require_token(token)
    url = "%s%s" % (rdm_base_url(conf), PROFILE_ENDPOINT)
    result = _http_get_json(url, _auth_headers(t), timeout)
    data = result.get("data") if isinstance(result, dict) else None
    if not isinstance(data, dict) or not data.get("nick_name"):
        raise RdmError("profile 返回缺少 data.nick_name",
                       body=json.dumps(result, ensure_ascii=False))
    return str(data["nick_name"])


def get_own_machines(token=None, conf=None, page_num=1, page_size=10, timeout=10):
    """获取当前用户“占用设备”并保存到内存列表 own_machines:

    1) 先从 profile 取 data.nick_name;
    2) POST /api/bmc/rdm/machine/filter, body: {"pageNum":.., "pageSize":..}
       (该接口为 POST, 过滤参数放在 JSON body);
    3) 遍历返回 data.page_data, 将与 user_name == nick_name 的元素保存到
       内存列表 own_machines(每次调用重建该列表, 反映最新占用)并返回。
    """
    t = _require_token(token)
    nick = get_nick_name(token=t, conf=conf, timeout=timeout)
    url = "%s%s" % (rdm_base_url(conf), MACHINE_FILTER_ENDPOINT)
    result = _http_post_json(url, _auth_headers(t),
                             data={"pageNum": page_num, "pageSize": page_size},
                             timeout=timeout)
    data = result.get("data") if isinstance(result, dict) else None
    page_data = None
    if isinstance(data, dict):
        if "page_data" in data:
            page_data = data["page_data"]
        elif "pageData" in data:        # 兼容 camelCase: pageData
            page_data = data["pageData"]
    if not isinstance(page_data, list):
        raise RdmError("machine/filter 返回 data 缺少 page_data 列表",
                       body=json.dumps(result, ensure_ascii=False))
    matched = [m for m in page_data
               if isinstance(m, dict) and str(m.get("user_name", "")) == nick]
    own_machines.clear()
    own_machines.extend(matched)
    return own_machines


def logout(token=None, conf=None, timeout=10):
    """退出登录: POST /api/bmc/rdm/auth/logout(带登录 token) 使服务端会话失效,
    并清理本地缓存的 _token(退出登录状态)。

    - 未登录(无 token): 直接清理本地状态并返回 None, 不发请求
    - 已登录: 调用成功返回服务端 JSON; 失败抛 RdmError(本地 _token 仍已清理)
    说明: 已取到的占用设备列表 own_machines 保留在内存, 供后续使用。
    """
    global _token
    t = token or _token or ""
    _token = None          # 无论服务端结果如何, 本地登录状态立即清除
    if not t:
        return None
    url = "%s%s" % (rdm_base_url(conf), LOGOUT_ENDPOINT)
    return _http_post_json(url, _auth_headers(t), timeout=timeout)


def send_save_configuration(bmc_ip, username="", password="", keep=True, timeout=5):
    """BMC “保留配置”开关上报:

    POST https://{bmc_ip}/redfish/v1/UpdateService/Actions/UpdateService.SaveConfiguration
    body: 开启 {"ConfigList":["Snmp","User","Network","Ntp","Sel","AuditLog","Bios"]}
          关闭 {"ConfigList": []}
    使用所选设备的账户/密码做 Basic 认证; BMC 为自签名 https 证书, 不做校验。
    返回解析后的 JSON; 无响应体(如 204 No Content)返回 None; 失败抛 RdmError。
    """
    url = "https://%s%s" % (bmc_ip, SAVE_CONFIGURATION_PATH)
    payload = json.dumps({"ConfigList": SAVE_CONFIGURATION_ITEMS if keep else []}).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "FMana/1.0",
    }
    if username:
        cred = base64.b64encode(("%s:%s" % (username, password)).encode("utf-8")).decode("ascii")
        headers["Authorization"] = "Basic %s" % cred
    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    ctx = ssl._create_unverified_context()   # BMC 自签名证书
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            status = resp.getcode()
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        body = ""
        if e.fp is not None:
            try:
                body = e.fp.read().decode("utf-8", errors="replace")
            except Exception:
                body = ""
        raise RdmError("SaveConfiguration 请求失败, HTTP %s @ %s" % (e.code, url),
                       status=e.code, body=body) from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RdmError("SaveConfiguration 网络错误: %s @ %s" % (e, url)) from e
    if not raw.strip():
        return None                      # 204 No Content
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, ValueError) as e:
        raise RdmError("SaveConfiguration 返回非 JSON, HTTP %s @ %s" % (status, url),
                       status=status, body=raw) from e

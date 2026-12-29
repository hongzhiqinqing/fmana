# -*- coding: utf-8 -*-
"""BMC 镜像升级模块（通过 Redfish 上传并执行固件升级）。

流程（三步, 均已实现）:
    1) 上传镜像:  POST https://{bmc_ip}/redfish/v1/UpdateService/FirmwareInventory
       - Content-Type: application/octet-stream, 请求体为镜像文件本身（文件流式上传, 不整文件载入内存）
       - 认证:       Basic, 账户/密码与“保留配置”上报同源（设备 ipv4 + 定制项 user/passwd）
    2) 开始升级:  POST https://{bmc_ip}/redfish/v1/UpdateService/Actions/UpdateService.SimpleUpdate
       - body: {"ImageURI": "/tmp/fwimage", "Targets": [".../FirmwareInventory/ActiveBMC"]}
       - 从响应体取 Id 缓存为 task_id
    3) 获取进度:  每隔 POLL_INTERVAL 秒 GET .../TaskService/Tasks/{task_id}, 取 PercentComplete

如真实 BMC 的 SimpleUpdate 请求体/目标或任务字段有差异, 调整 SIMPLE_UPDATE_BODY /
poll_upgrade_progress() 中的字段即可; 认证与上传保持同源(Basic)。

统一标准库 http.client 实现; BMC 为自签名 https 证书, 不做校验; 失败抛 UpgradeError。
"""
import base64
import http.client
import json
import os
import ssl
import time

# 第一步: 镜像上传目标（用户指定）
FIRMWARE_INVENTORY_PATH = "/redfish/v1/UpdateService/FirmwareInventory"

# 第二步: 开始升级(SimpleUpdate) 与 第三步: 升级任务进度查询
SIMPLE_UPDATE_PATH = "/redfish/v1/UpdateService/Actions/UpdateService.SimpleUpdate"
TASK_PATH_PREFIX = "/redfish/v1/TaskService/Tasks/"

# SimpleUpdate 请求体（用户指定; 可整体/局部覆盖, 适配真实 BMC）
SIMPLE_UPDATE_BODY = {
    "ImageURI": "/tmp/fwimage.bin",
    "Targets": ["/redfish/v1/UpdateService/FirmwareInventory/ActiveBMC"],
}

UPLOAD_TIMEOUT = 3600          # 大镜像上传给足时间（秒）
REQUEST_TIMEOUT = 10           # 第二步/第三步单次请求超时（秒）
POLL_INTERVAL = 2.0            # 升级进度轮询间隔（秒）


class UpgradeError(Exception):
    """镜像上传/升级异常（含 HTTP 状态码与响应内容）"""

    def __init__(self, message, status=None, body=None):
        super().__init__(message)
        self.status = status
        self.body = body


def _auth_headers(username, password):
    """Basic 认证请求头; 未给用户名时不加 Authorization"""
    headers = {
        "Accept": "*/*",
        "User-Agent": "FMana/1.0",
    }
    if username:
        cred = base64.b64encode(("%s:%s" % (username, password)).encode("utf-8")).decode("ascii")
        headers["Authorization"] = "Basic %s" % cred
    return headers


class _CountingFile:
    """包装二进制文件: 以块为单位 read(), 按文件总大小回调上传进度(0-100)"""

    def __init__(self, fh, total, progress_cb=None):
        self._fh = fh
        self._total = total or 0
        self._read = 0
        self._progress_cb = progress_cb
        self._last_pct = -1

    def read(self, size=-1):
        data = self._fh.read(size)
        if data:
            self._read += len(data)
            self._report()
        return data

    def _report(self):
        if not self._progress_cb or not self._total:
            return
        pct = int(self._read * 100.0 / self._total)
        if pct != self._last_pct:
            self._last_pct = pct
            try:
                self._progress_cb(pct)
            except Exception:
                pass


def upload_firmware_image(bmc_ip, username="", password="", image_path="",
                          timeout=UPLOAD_TIMEOUT, progress_cb=None):
    """第一步: 上传镜像文件到 BMC 的 FirmwareInventory。

    POST https://{bmc_ip}/redfish/v1/UpdateService/FirmwareInventory
    Content-Type: application/octet-stream, body 为镜像文件本身(流式分块, 不整体载入内存);
    显式携带 Content-Length 与 Basic 认证。
    成功(2xx)返回解析后的 JSON, 204 无响应体返回 None; 失败抛 UpgradeError。
    """
    if not image_path or not os.path.isfile(image_path):
        raise UpgradeError("镜像文件不存在: %s" % image_path)
    size = os.path.getsize(image_path)
    url = "https://%s%s" % (bmc_ip, FIRMWARE_INVENTORY_PATH)
    headers = _auth_headers(username, password)
    headers["Content-Type"] = "application/octet-stream"
    headers["Content-Length"] = str(size)

    ctx = ssl._create_unverified_context()   # BMC 自签名证书
    fh = open(image_path, "rb")
    conn = None
    try:
        conn = http.client.HTTPSConnection(bmc_ip, timeout=timeout, context=ctx)
        conn.request("POST", FIRMWARE_INVENTORY_PATH,
                     body=_CountingFile(fh, size, progress_cb), headers=headers)
        resp = conn.getresponse()
        status = resp.status
        raw = resp.read().decode("utf-8", errors="replace")
        if not (200 <= status < 300):
            raise UpgradeError("镜像上传失败, HTTP %s @ %s" % (status, url),
                               status=status, body=raw)
    except UpgradeError:
        raise
    except (http.client.HTTPException, TimeoutError, OSError) as e:
        raise UpgradeError("镜像上传网络错误: %s @ %s" % (e, url)) from e
    finally:
        try:
            fh.close()
        except Exception:
            pass
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    if not raw.strip():
        return None                      # 204 No Content
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, ValueError) as e:
        raise UpgradeError("镜像上传返回非 JSON, HTTP %s @ %s" % (status, url),
                           status=status, body=raw) from e


def _https_json(method, bmc_ip, path, username="", password="", body=None, timeout=REQUEST_TIMEOUT):
    """通用 HTTPS JSON 请求: 返回解析后的 JSON(dict/None); 失败抛 UpgradeError。

    body 为 None 时 GET(无请求体), 否则按 application/json POST/PUT。
    """
    headers = _auth_headers(username, password)
    headers["Accept"] = "application/json"
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    url = "https://%s%s" % (bmc_ip, path)

    ctx = ssl._create_unverified_context()   # BMC 自签名证书
    conn = None
    try:
        conn = http.client.HTTPSConnection(bmc_ip, timeout=timeout, context=ctx)
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        status = resp.status
        raw = resp.read().decode("utf-8", errors="replace")
    except (http.client.HTTPException, TimeoutError, OSError) as e:
        raise UpgradeError("%s 网络错误: %s @ %s" % (method, e, url)) from e
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    if not (200 <= status < 300):
        raise UpgradeError("%s 失败, HTTP %s @ %s" % (method, status, url),
                           status=status, body=raw)
    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, ValueError) as e:
        raise UpgradeError("%s 返回非 JSON, HTTP %s @ %s" % (method, status, url),
                           status=status, body=raw) from e


def start_upgrade(bmc_ip, username="", password="", body=None, timeout=REQUEST_TIMEOUT):
    """第二步: 通过 SimpleUpdate 开始升级, 返回响应体中的任务 Id(缓存供进度轮询使用)。

    POST .../UpdateService/Actions/UpdateService.SimpleUpdate
    body 默认 SIMPLE_UPDATE_BODY, 可传 dict 部分覆盖。
    """
    payload = dict(SIMPLE_UPDATE_BODY)
    if body:
        payload.update(body)
    result = _https_json("POST", bmc_ip, SIMPLE_UPDATE_PATH,
                         username, password, body=payload, timeout=timeout)
    if not isinstance(result, dict):
        raise UpgradeError("开始升级返回非对象: %s" % (result,))
    task_id = result.get("Id")
    if not task_id:
        # 兜底: 从 @odata.id(形如 .../TaskService/Tasks/<id>)提取
        odata = result.get("@odata.id")
        if odata:
            task_id = str(odata).rstrip("/").rsplit("/", 1)[-1]
    if not task_id:
        raise UpgradeError("开始升级响应未包含 Id 字段: %s" % (result,))
    # [诊断] 打印 SimpleUpdate 响应与最终使用的任务 Id, 便于定位“升级进度获取不到”的原因
    print("[升级诊断] SimpleUpdate 响应键: %s" % list(result.keys()))
    print("[升级诊断] 提取的 task_id: %r (Id=%r, @odata.id=%r)" % (task_id, result.get("Id"), result.get("@odata.id")))
    return task_id


def poll_upgrade_progress(bmc_ip, username="", password="", task_id="", timeout=REQUEST_TIMEOUT):
    """第三步: 查询升级任务进度, 返回 PercentComplete(0-100)。

    GET .../TaskService/Tasks/{task_id}; 任务无 PercentComplete 字段时返回 None(继续轮询)。
    """
    if not task_id:
        raise UpgradeError("轮询进度缺少任务 Id")
    result = _https_json("GET", bmc_ip, TASK_PATH_PREFIX + str(task_id),
                         username, password, timeout=timeout)
    if not isinstance(result, dict):
        # [诊断] 打印非对象返回, 便于定位进度获取不到的原因
        print("[升级诊断] 任务 %s 返回非对象: %r" % (task_id, result))
        return None
    pct = result.get("PercentComplete")
    # [诊断] 打印任务响应键与百分比, 便于定位“升级进度获取不到”的原因
    print("[升级诊断] 任务 %s 响应键=%s PercentComplete=%r TaskState=%r" % (
        task_id, list(result.keys()), result.get("PercentComplete"), result.get("TaskState")))
    if pct is None:
        return None
    try:
        return int(pct)
    except (TypeError, ValueError):
        return None


def upgrade_image(bmc_ip, username="", password="", image_path="",
                  stage_cb=None, upload_cb=None, upgrade_cb=None,
                  upload_timeout=UPLOAD_TIMEOUT, poll_interval=POLL_INTERVAL,
                  request_timeout=REQUEST_TIMEOUT):
    """三步完整编排: 上传镜像 → SimpleUpdate 开始升级 → 每 poll_interval 秒轮询进度。

    回调(都在调用线程执行, UI 侧请自行转主线程):
        stage_cb(stage):   "upload" 上传阶段 / "upgrading" 升级阶段(开始升级前一刻触发)
        upload_cb(pct):    镜像上传进度 0-100
        upgrade_cb(pct):   升级任务 PercentComplete 0-100
    返回: 升级任务 Id。
    """
    if stage_cb:
        stage_cb("upload")
    upload_firmware_image(bmc_ip, username, password, image_path,
                          timeout=upload_timeout, progress_cb=upload_cb)
    if stage_cb:
        stage_cb("upgrading")
    task_id = start_upgrade(bmc_ip, username, password, timeout=request_timeout)
    while True:
        try:
            pct = poll_upgrade_progress(bmc_ip, username, password,
                                        task_id, timeout=request_timeout)
        except UpgradeError:
            break   # 任务已不存在(通常代表升级结束) → 视为完成
        if pct is not None:
            if upgrade_cb:
                upgrade_cb(pct)
            if pct >= 100:
                break
        time.sleep(poll_interval)
    return task_id


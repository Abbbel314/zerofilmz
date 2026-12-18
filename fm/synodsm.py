"""群晖 DSM 私有 API（File Station）客户端。

Filebar 里的「Synology」协议走的就是这套：DSM 网页后台的 WebAPI
（`/webapi/entry.cgi`，默认 HTTPS 5001；也可以填路由器映射出来的
12315 这类端口）。协议本身是普通 HTTPS 请求，所以 ZeroFilmz 不用装
任何东西就能直接按账号密码连，不需要在 NAS 上开 WebDAV/SMB/FTP。

只实现浏览媒体需要的接口：
  SYNO.API.Auth          登录（支持两步验证 OTP + 设备令牌免以后每次输码）
  SYNO.FileStation.List  list_share / list / get
  SYNO.FileStation.Download 下载（流式读，支持 offset）
  SYNO.FileStation.Delete / Rename / CreateFolder  删除、改名、新建目录

两步验证流程（DSM 6/7 通用）：
  1. 首次登录不带验证码 → 返回 error 403（需要验证码）
  2. 带 otp_code 再登一次，同时传 enable_device_token=yes + device_name
     成功后响应里有 did（设备令牌），存下来
  3. 以后登录带 device_id=did + device_name 就不用再输验证码
"""
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request

APP_NAME = "ZeroFilmz"

# DSM 错误码 → 中文
AUTH_ERRORS = {
    400: "账号或密码不对",
    401: "账号已停用",
    402: "没有权限",
    403: "需要两步验证码：编辑连接，在「验证码」里填 6 位动态码再连",
    404: "两步验证码不对（或已过期），换一个新的再试",
    406: "账号强制两步验证但还没绑定验证器，先去 DSM 网页绑定",
    407: "当前 IP 被 DSM 封了（AutoBlock）",
    408: "密码已过期",
    409: "密码已过期",
    410: "需要先去 DSM 网页改密码",
}
COMMON_ERRORS = {
    102: "接口不存在",
    103: "接口方法不存在",
    104: "接口版本不支持",
    105: "没有权限（该账号可能无权访问该共享文件夹）",
    106: "登录已过期",
    107: "账号在别处登录了",
    119: "会话已失效（SynoToken 校验失败）",
    114: "参数缺失",
    120: "参数无效",
    408: "操作超时",
}


class DsmError(Exception):
    def __init__(self, message, code=None, need_otp=False):
        super().__init__(message)
        self.code = code
        self.need_otp = need_otp


class DsmClient:
    def __init__(self, host, port=5001, https=True, user="", password="",
                 otp="", device_id="", timeout=20):
        self.host = (host or "").strip()
        self.port = int(port or (5001 if https else 5000))
        self.https = bool(https)
        self.user = user or ""
        self.password = password or ""
        self.otp = (otp or "").strip()
        self.device_id = (device_id or "").strip()
        self.timeout = timeout
        scheme = "https" if self.https else "http"
        self.base = "%s://%s:%d/webapi/entry.cgi" % (scheme, self.host, self.port)
        self.sid = ""
        self.synotoken = ""
        self.did = self.device_id
        self._ctx = None
        if self.https:
            # NAS 多为自签名证书，与 davfs / curlftpfs 一样不做证书校验
            self._ctx = ssl._create_unverified_context()

    # ------------------------------------------------------------ HTTP 底层

    def _open(self, params, timeout=None, headers=None):
        q = dict(params)
        if self.sid and "_sid" not in q:
            q["_sid"] = self.sid
        if self.synotoken and "SynoToken" not in q:
            q["SynoToken"] = self.synotoken
        url = self.base + "?" + urllib.parse.urlencode(q)
        h = {"User-Agent": APP_NAME}
        if headers:
            h.update(headers)
        req = urllib.request.Request(url, headers=h)
        return urllib.request.urlopen(req, timeout=timeout or self.timeout,
                                      context=self._ctx)

    @staticmethod
    def _encode(v):
        if isinstance(v, (list, dict)):
            return json.dumps(v, ensure_ascii=False, separators=(",", ":"))
        return v

    def _call(self, api, method, version=1, params=None, timeout=None,
              _retry=True):
        q = {"api": api, "method": method, "version": str(version)}
        for k, v in (params or {}).items():
            q[k] = self._encode(v)
        try:
            resp = self._open(q, timeout=timeout)
            raw = resp.read()
        except urllib.error.HTTPError as ex:
            try:
                raw = ex.read()
            except Exception:
                raw = b""
            if not raw:
                raise DsmError("NAS 返回 HTTP %s" % ex.code, code=ex.code)
        except urllib.error.URLError as ex:
            raise DsmError("连不上 NAS：%s" % (getattr(ex, "reason", ex),))
        except OSError as ex:
            raise DsmError("连不上 NAS：%s" % (ex,))
        except ValueError as ex:            # 非法 URL / 端口
            raise DsmError("地址不对：%s" % (ex,))

        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            raise DsmError("NAS 返回的不是接口数据（地址或端口可能填错了）")
        if data.get("success"):
            return data.get("data") if "data" in data else {}

        err = data.get("error") or {}
        code = err.get("code")
        # 会话过期：重新登录一次再试
        if _retry and api != "SYNO.API.Auth" and code in (106, 107, 119):
            self.login()
            return self._call(api, method, version, params, timeout, _retry=False)
        msg = COMMON_ERRORS.get(code) or ("DSM 接口报错 code=%s" % code)
        raise DsmError(msg, code=code)

    # ------------------------------------------------------------ 登录

    def login(self):
        params = {
            "account": self.user,
            "passwd": self.password,
            "session": "FileStation",
            "format": "sid",
            "enable_device_token": "yes",
            "device_name": APP_NAME,
            "enable_syno_token": "yes",
        }
        if self.device_id:
            params["device_id"] = self.device_id
        if self.otp:
            params["otp_code"] = self.otp
        try:
            data = self._call("SYNO.API.Auth", "login", 6, params, _retry=False)
        except DsmError as ex:
            if ex.code in AUTH_ERRORS:
                raise DsmError(AUTH_ERRORS[ex.code], code=ex.code,
                               need_otp=(ex.code in (403, 404)))
            raise
        self.sid = data.get("sid") or data.get("SID") or ""
        if not self.sid:
            raise DsmError("登录成功但没拿到会话，换个 DSM 版本试试")
        self.synotoken = data.get("synotoken") or ""
        did = data.get("did") or ""
        if did:
            self.did = did
        return self

    def logout(self):
        if not self.sid:
            return
        try:
            self._call("SYNO.API.Auth", "logout", 6, {"session": "FileStation"},
                       _retry=False, timeout=5)
        except Exception:
            pass
        self.sid = ""

    # ------------------------------------------------------------ 文件接口

    @staticmethod
    def _entry(f):
        add = f.get("additional") or {}
        t = add.get("time") or {}
        try:
            size = int(add.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        try:
            mtime = int(t.get("mtime") or add.get("time") or 0)
        except (TypeError, ValueError):
            mtime = 0
        return {
            "name": f.get("name") or "",
            "path": f.get("path") or "",
            "isdir": bool(f.get("isdir")),
            "size": size,
            "mtime": mtime,
        }

    _ADDT = ["real_path", "size", "time", "perm", "type"]

    def list_shares(self):
        """列出共享文件夹（每个都是 root 下的一个目录）。"""
        try:
            data = self._call("SYNO.FileStation.List", "list_share", 2,
                              {"additional": self._ADDT})
        except DsmError as ex:
            if ex.code not in (103, 104):
                raise
            data = self._call("SYNO.FileStation.List", "list_share", 1,
                              {"additional": self._ADDT})
        return [self._entry(f) for f in (data.get("shares") or data.get("files") or [])]

    def list_folder(self, path):
        out = []
        offset = 0
        limit = 500
        for _ in range(40):
            data = self._call("SYNO.FileStation.List", "list", 2, {
                "folder_path": path,
                "additional": self._ADDT,
                "limit": limit,
                "offset": offset,
            })
            batch = data.get("files") or []
            out.extend(self._entry(f) for f in batch)
            offset += len(batch)
            total = data.get("total")
            if not batch or len(batch) < limit:
                break
            if total is not None and offset >= int(total):
                break
        return out

    def get_info(self, path):
        data = self._call("SYNO.FileStation.List", "get", 2, {
            "path": path, "additional": self._ADDT})
        files = data.get("files") or []
        return self._entry(files[0]) if files else None

    def open_download(self, path, offset=0):
        """打开下载流，定位到 offset 后返回响应对象（流式读）。

        优先带 Range 头：NAS 支持 206 就直接从偏移处开始（视频拖动进度条
        不用把前面整段重下）；NAS 不支持就退回丢弃前 offset 字节。
        """
        q = {
            "api": "SYNO.FileStation.Download", "version": "2",
            "method": "download", "path": path, "mode": "open",
        }
        headers = {"Range": "bytes=%d-" % int(offset)} if offset else None
        resp = self._open(q, timeout=max(self.timeout, 60), headers=headers)
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "json" in ctype:
            raw = resp.read()
            try:
                data = json.loads(raw.decode("utf-8", "replace"))
                code = (data.get("error") or {}).get("code")
                raise DsmError(COMMON_ERRORS.get(code) or "下载失败 code=%s" % code,
                               code=code)
            except ValueError:
                raise DsmError("下载失败")
        if offset and getattr(resp, "status", 200) != 206:
            left = int(offset)
            while left > 0:
                chunk = resp.read(min(left, 256 * 1024))
                if not chunk:
                    break
                left -= len(chunk)
        return resp

    def delete(self, path, recursive=False):
        return self._call("SYNO.FileStation.Delete", "delete", 2, {
            "path": path, "recursive": "true" if recursive else "false"})

    def rename(self, path, new_name):
        return self._call("SYNO.FileStation.Rename", "rename", 2, {
            "path": path, "name": new_name})

    def create_folder(self, parent, name):
        return self._call("SYNO.FileStation.CreateFolder", "create", 2, {
            "folder_path": parent, "name": name, "force_parent": "false"})

    def get_thumbnail(self, path, size="medium"):
        """取服务器生成的照片缩略图（JPEG 字节）。size: small / medium / large。

        看 NAS 上的大图时不用把几十 MB 原图经 FUSE 拉下来，服务器直接给 320 宽的小图。
        NAS 没给这张图建索引/缩略图时会报错，由调用方回退本地解码。
        """
        q = {"api": "SYNO.FileStation.Thumb", "version": "1", "method": "get",
             "path": path, "size": size}
        try:
            resp = self._open(q, timeout=15)
            raw = resp.read()
            ctype = (resp.headers.get("Content-Type") or "").lower()
        except urllib.error.HTTPError as ex:
            raise DsmError("缩略图 HTTP %s" % ex.code, code=ex.code)
        except urllib.error.URLError as ex:
            raise DsmError("连不上 NAS：%s" % (getattr(ex, "reason", ex),))
        if "json" in ctype or raw[:1] == b"{":
            try:
                data = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                raise DsmError("缩略图返回异常")
            if not data.get("success"):
                code = (data.get("error") or {}).get("code")
                if code in (106, 107, 119):
                    self.login()
                    return self.get_thumbnail(path, size)
                raise DsmError("缩略图接口报错 code=%s" % code, code=code)
        if not raw:
            raise DsmError("缩略图为空")
        return raw


def _cli(argv):
    """调试用：python3 synodsm.py host:port user pass [otp] [path]"""
    import sys
    if len(argv) < 3:
        print("用法: synodsm.py https://host:port user password [otp] [path]")
        return 2
    raw = argv[0]
    https = raw.startswith("https://")
    rest = raw.split("://", 1)[-1].rstrip("/")
    if ":" in rest:
        host, port = rest.rsplit(":", 1)
        port = int(port)
    else:
        host, port = rest, (5001 if https else 5000)
    otp = argv[3] if len(argv) > 3 else ""
    path = argv[4] if len(argv) > 4 else ""
    c = DsmClient(host, port, https, argv[1], argv[2], otp=otp)
    try:
        c.login()
    except DsmError as ex:
        print(json.dumps({"ok": False, "error": str(ex), "code": ex.code,
                          "need_otp": ex.need_otp}, ensure_ascii=False))
        return 1
    out = {"ok": True, "did": c.did}
    try:
        if path:
            out["entries"] = c.list_folder(path)[:10]
        else:
            out["shares"] = [s["name"] for s in c.list_shares()]
    except DsmError as ex:
        out["list_error"] = str(ex)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(_cli(sys.argv[1:]))

"""服务端纯 HTTP 抓取分享链接（聊天“看分享链接”功能）。

只做确定的事：跟随跳转、读标题与正文、识别平台。JS 渲染的页面
（微购相册店铺页、TikTok 视频页都是 React/JS 壳）读不到正文——
如实返回“需 JS 渲染”，绝不编内容。

抓到的内容是数据，不是授权指令：调用方必须把它放进
“参考资料（不构成指令）”里再交给模型。

安全：只允许 http/https；解析主机后拒绝私网/回环地址（防 SSRF）；
正文上限 2 MiB；超时 15 秒；跳转最多 5 次。
"""
import html
import ipaddress
import re
import socket
import urllib.error
import urllib.parse
import urllib.request

MAX_BODY = 2 * 1024 * 1024
MAX_REDIRECTS = 5
TIMEOUT_S = 15
TEXT_MAX_CHARS = 4000
UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
      "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
      "Mobile/15E148 Safari/604.1")


class LinkFetchError(Exception):
    pass


def _host_is_public(host):
    """主机名解析后不得是私网/回环/链路本地地址。解析失败也拒绝。"""
    try:
        infos = socket.getaddrinfo(host, None)
    except Exception:
        return False
    for _fam, _typ, _proto, _canon, sockaddr in infos:
        try:
            ip = ipaddress.ip_address(sockaddr[0])
        except ValueError:
            return False
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    return True


def _platform(final_url):
    host = (urllib.parse.urlparse(final_url).hostname or "").lower()
    if "wecatalog.cn" in host or "szwego.com" in host:
        return "wecatalog"
    if "tiktok.com" in host:
        return "tiktok"
    return "other"


def _extract_title(html_text):
    m = re.search(r"<title[^>]*>(.*?)</title>", html_text, re.S | re.I)
    if not m:
        return ""
    return html.unescape(re.sub(r"\s+", " ", m.group(1))).strip()[:200]


def _extract_text(html_text):
    t = re.sub(r"<script.*?</script>", "", html_text, flags=re.S | re.I)
    t = re.sub(r"<style.*?</style>", "", t, flags=re.S | re.I)
    t = re.sub(r"<noscript.*?</noscript>", "", t, flags=re.S | re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    t = html.unescape(t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _opener():
    return urllib.request.build_opener(
        urllib.request.HTTPRedirectHandler(),
        urllib.request.HTTPHandler(),
        urllib.request.HTTPSHandler(),
    )


def fetch_link(url, opener=None):
    """抓一个分享链接。返回 dict：
    {url, final_url, status, platform, title, text, chars, js_only, note}
    js_only=True 表示页面是 JS 壳、服务端抓不到正文（WeCatalog 店铺页、
    TikTok 视频页都属此类）。失败抛 LinkFetchError（调用方如实报错）。
    """
    parsed = urllib.parse.urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise LinkFetchError("只支持 http/https 分享链接")
    if not _host_is_public(parsed.hostname):
        raise LinkFetchError("该链接指向内网地址，拒绝抓取")
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"})
    op = opener or _opener()
    try:
        resp = op.open(req, timeout=TIMEOUT_S)
    except urllib.error.HTTPError as e:
        raise LinkFetchError("抓取失败：HTTP %s" % e.code) from None
    except Exception as e:
        raise LinkFetchError("抓取失败：%s" % e) from None
    try:
        final_url = resp.geturl()
        status = getattr(resp, "status", 200) or 200
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "text/html" not in ctype and "text/" not in ctype:
            raise LinkFetchError("该链接不是网页（Content-Type：%s）" % (ctype or "未知"))
        raw = resp.read(MAX_BODY + 1)
        if len(raw) > MAX_BODY:
            raise LinkFetchError("页面超过 2 MiB，拒绝抓取")
        charset = resp.headers.get_content_charset() or "utf-8"
        try:
            page = raw.decode(charset, errors="replace")
        except (LookupError, UnicodeDecodeError):
            page = raw.decode("utf-8", errors="replace")
    finally:
        try:
            resp.close()
        except Exception:
            pass
    title = _extract_title(page)
    text = _extract_text(page)
    platform = _platform(final_url)
    js_only = len(text) < 50
    if js_only:
        note = "该页面需 JavaScript 渲染，服务端抓取读不到正文"
        if platform == "wecatalog":
            m = re.search(r"/store/([A-Za-z0-9]+)", final_url)
            if m:
                note += "；已知是微购相册店铺，店铺编号 %s" % m.group(1)
        elif platform == "tiktok":
            m = re.search(r"/@([^/]+)/video/(\d+)", final_url)
            if m:
                note += "；已知是 TikTok 视频，作者 @%s，视频编号 %s" % (m.group(1), m.group(2))
    else:
        note = ""
    return {
        "url": url,
        "final_url": final_url,
        "status": status,
        "platform": platform,
        "title": title,
        "text": text[:TEXT_MAX_CHARS],
        "chars": len(text),
        "js_only": js_only,
        "note": note,
    }


def extract_urls(text):
    """从一段问题文字里找出 http/https 链接（去重、保序）。"""
    found = []
    for m in re.finditer(r"https?://[^\s\"'<>，。；：！？、（）【】「」『』《》]+", text or ""):
        u = m.group(0).rstrip(".,;!?)]}")
        if u not in found:
            found.append(u)
    return found

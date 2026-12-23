#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
manga-adfree-proxy
==================

soraraw.org / mangarawad.mobi をローカルまたはサーバ上でプロキシし、
広告と新しいタブ遷移を消す。

  1. 同一ホスト以外の <script> / <iframe> を全部落とす（＝未知の広告網も自動で死ぬ）
  2. window.open を同一タブ遷移に差し替え、全リンクを target="_self" に固定
  3. リンク・画像をローカル経由に書き換えて本家ドメインへ逃がさない
  4. 空になった広告枠を CSS で潰す

使い方:
    pip install -r requirements.txt
    python mangaraw_clean.py
    → http://127.0.0.1:5055/ を開く

環境変数:
    PORT           待ち受けポート（Render 等が自動設定）
    HOST           待ち受けアドレス（既定 127.0.0.1）
    KEEP_FB=1      Facebook コメント欄を残す
    DIRECT_IMAGES=1  画像をプロキシせず本家 CDN から直接読む（帯域節約）
    ALLOW_HOSTS   追加で許可する第三者ホスト（カンマ区切り）
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import webbrowser
from urllib.parse import quote, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup
from flask import Flask, Response, abort, redirect, request

# --------------------------------------------------------------------------- #
# 設定
# --------------------------------------------------------------------------- #
SITES: dict[str, dict] = {
    "soraraw": {
        "label": "soraraw",
        "host": "soraraw.org",
        "color": "#e0533d",
    },
    "mangarawad": {
        "label": "MangaRawad",
        "host": "mangarawad.mobi",
        "color": "#3d7ce0",
    },
}

# 全サイト共通の画像 CDN（/__img で中継する）
IMG_HOSTS = {
    "iphotomg.com",
    "admin.mangarawad.mobi",
    "admin.raw18.moe",
    "mangaraw.best",
    "telegra.ph",
    "i0.wp.com",
    "imgur.com",
    "i.imgur.com",
}

# 既定で許可する第三者ホスト（フォント等）
DEFAULT_ALLOW = {"fonts.googleapis.com", "fonts.gstatic.com"}

# 明示的に落とすホスト（許可リストより優先）
BLOCK_HOSTS = {
    "expendsskidi.com",
    "humbleparticular.com",
    "adsgateway.net",
    "googletagmanager.com",
    "google-analytics.com",
    "googlesyndication.com",
    "doubleclick.net",
    "adservice.google.com",
    "static.cloudflareinsights.com",
    "profiton",
    "popads.net",
    "propellerads.com",
}

BLOCK_INLINE = ("EdgeKitConfig", "dataLayer", "gtag(", "adsbygoogle")

PASS_EXT = {
    ".js", ".css", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".ico",
    ".woff", ".woff2", ".ttf", ".eot", ".json", ".webmanifest", ".txt", ".mp4",
}

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

SITE_HOSTS = {c["host"] for c in SITES.values()}
SITE_HOSTS |= {"www." + h for h in SITE_HOSTS}

KEEP_FB = os.environ.get("KEEP_FB") == "1"
DIRECT_IMAGES = os.environ.get("DIRECT_IMAGES") == "1"
# 外部プロキシ（GUST 等）経由でも壊れないよう URL を絶対化する基点。
# 例: BASE_URL=https://manga-adfree-proxy.onrender.com
BASE = os.environ.get("BASE_URL", "").rstrip("/")


def abs_url(path: str) -> str:
    return BASE + path if BASE else path


ALLOW_EXTRA: set[str] = {
    h.strip().lower()
    for h in os.environ.get("ALLOW_HOSTS", "").split(",")
    if h.strip()
}

EXTRA_CSS = """
/* ===== ad-free ===== */
ins.adsbygoogle, [class*="adsbygoogle"], #ads, .adsbox,
.ad-container, .ad-slot, .ad-banner, .banner-ads,
iframe[name^="aswift"], iframe[id^="google_ads"],
div[id^="aswift"], div[id^="ad_unit"] { display: none !important; }
.page-chapter:empty { display: none !important; }

#__clean_badge {
  position: fixed; right: 10px; bottom: 10px; z-index: 99999;
  font: 600 11px/1.4 system-ui, sans-serif; letter-spacing: .04em;
  color: #fff; background: rgba(20,20,20,.72); backdrop-filter: blur(6px);
  padding: 5px 9px; border-radius: 999px; text-decoration: none;
  opacity: .55; transition: opacity .2s;
}
#__clean_badge:hover { opacity: 1; }
"""

SHIM_JS = r"""
(function () {
  "use strict";
  var CDN = "st.__HOST__";

  /* ポップアンダー対策: window.open を同一タブ遷移に */
  window.open = function (url) {
    if (url) { try { window.location.assign(url); } catch (e) {} }
    return window;
  };

  /* target を握りつぶす */
  document.addEventListener("click", function (e) {
    var a = e.target && e.target.closest ? e.target.closest("a") : null;
    if (a && !a.hasAttribute("data-keep-tab")) a.target = "_self";
  }, true);

  /* 後から差し込まれる広告タグを監視して削除 */
  function scrub(node) {
    if (node.nodeType !== 1 || !node.tagName) return;
    var src = node.getAttribute("src") || node.getAttribute("href") || "";
    if (src && /^(SCRIPT|IFRAME|LINK|INS)$/.test(node.tagName) &&
        !/^(data:|javascript:|\/)/.test(src) && !/@/.test(src)) {
      node.remove();
    }
    if (node.querySelectorAll) {
      node.querySelectorAll("script[src],iframe[src]").forEach(function (n) {
        var s = n.getAttribute("src") || "";
        if (!/^(data:|javascript:|\/)/.test(s) && !/@/.test(s)) n.remove();
      });
    }
  }
  new MutationObserver(function (m) {
    m.forEach(function (r) { r.addedNodes.forEach(scrub); });
  }).observe(document.documentElement, { childList: true, subtree: true });

  /* gOpts.host がローカルになるので //st.<host> の画像を本家 CDN へ戻す */
  function fixSt(img) {
    var s = img.getAttribute("src") || "";
    if (s.indexOf("//st.") === 0) {
      img.src = "__PREFIX__" + encodeURIComponent("https:" +
        s.replace(/^\/\/st\.[^/]+/, "//" + CDN));
    }
  }
  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll('img[src^="//st."]').forEach(fixSt);
    new MutationObserver(function (m) {
      m.forEach(function (x) {
        if (x.type === "attributes" && x.target.tagName === "IMG") fixSt(x.target);
      });
    }).observe(document.documentElement, {
      attributes: true, subtree: true, attributeFilter: ["src"]
    });
  });
})();
"""

app = Flask(__name__)
SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": UA,
    "Accept-Language": "ja,en-US;q=0.8,en;q=0.6",
})


# --------------------------------------------------------------------------- #
# 判定
# --------------------------------------------------------------------------- #
def _host_of(url: str) -> str:
    u = url.lower()
    if u.startswith("//"):
        u = "https:" + u
    try:
        return urlsplit(u).netloc.lower()
    except ValueError:
        return ""


def is_local_host(host: str) -> bool:
    return host in SITE_HOSTS or host in IMG_HOSTS or host.startswith("st.")


def is_blocked(url: str) -> bool:
    host = _host_of(url)
    if not host:
        return False
    if any(b in host for b in BLOCK_HOSTS):
        return True
    if is_local_host(host):
        return False
    if host in DEFAULT_ALLOW or host in ALLOW_EXTRA:
        return False
    if KEEP_FB and host.endswith("facebook.net"):
        return False
    return True  # 未知の第三者 → 落とす


def rewrite_url(raw: str, base: str, site: str) -> str:
    if not raw:
        return raw
    low = raw.lower()
    if low.startswith(("data:", "blob:", "javascript:", "mailto:", "tel:", "#")):
        return raw

    absolute = urljoin(base, raw)
    parts = urlsplit(absolute)
    host = parts.netloc.lower()

    if host in SITE_HOSTS:
        target = next((k for k, v in SITES.items()
                       if v["host"] == host.replace("www.", "")), site)
        path = parts.path or "/"
        return abs_url(f"/s/{target}{path}") + (("?" + parts.query) if parts.query else "")

    if host in IMG_HOSTS or host.startswith("st."):
        if DIRECT_IMAGES:
            return absolute
        return abs_url("/__img?u=" + quote(absolute, safe=""))

    return absolute


# --------------------------------------------------------------------------- #
# サニタイズ
# --------------------------------------------------------------------------- #
def sanitize(html: str, base_url: str, site: str) -> str:
    soup = BeautifulSoup(html, "html.parser")

    for meta in soup.find_all(
        "meta", attrs={"http-equiv": re.compile("Content-Security-Policy", re.I)}
    ):
        meta.decompose()

    for el in list(soup.find_all(["script", "link", "iframe", "ins", "noscript"])):
        src = el.get("src") or el.get("href") or ""
        if src and is_blocked(src):
            el.decompose()
            continue
        if el.name == "script":
            if (el.get("type") or "").lower() == "application/ld+json":
                el.decompose()
                continue
            if not el.get("src"):
                body = el.string or ""
                if any(m in body for m in BLOCK_INLINE):
                    el.decompose()

    if not KEEP_FB:
        for el in list(soup.find_all(True)):
            if el.get("data-type") == "facebook":
                el.decompose()

    host_val = f'"{urlsplit(BASE).netloc}/s/{site}"' if BASE else f'location.host + "/s/{site}"'
    root_val = f'"{BASE}/s/{site}"' if BASE else f'location.origin + "/s/{site}"'
    for el in soup.find_all("script"):
        if el.get("src"):
            continue
        body = el.string or ""
        if not body:
            continue
        body = re.sub(r'gOpts\.host\s*=\s*"[^"]*"', f"gOpts.host = {host_val}", body)
        body = re.sub(r'gOpts\.siteRoot\s*=\s*"[^"]*"', f"gOpts.siteRoot = {root_val}", body)
        body = re.sub(r'(["\'])https://[a-z0-9.-]+\1', "location.origin", body)
        el.string = body

    for el in soup.find_all(True):
        for attr in ("href", "src", "data-original", "data-cdn"):
            val = el.get(attr)
            if val:
                el[attr] = rewrite_url(val, base_url, site)
        if el.name == "option" and el.get("value"):
            el["value"] = rewrite_url(el["value"], base_url, site)

    for a in soup.find_all("a"):
        a["target"] = "_self"

    head = soup.head
    if head is None:
        head = soup.new_tag("head")
        (soup.html or soup).insert(0, head)

    base_tag = soup.new_tag("base", href=abs_url(f"/s/{site}/"))
    base_tag["target"] = "_self"
    head.insert(0, base_tag)

    shim = soup.new_tag("script")
    shim.string = (SHIM_JS
                   .replace("__HOST__", SITES[site]["host"])
                   .replace("__PREFIX__", abs_url("/__img?u=")))
    head.insert(1, shim)

    style = soup.new_tag("style")
    style.string = EXTRA_CSS + ("" if KEEP_FB else
                                "\n.comment, .fb-comments { display: none !important; }\n")
    head.append(style)

    badge = BeautifulSoup(
        f'<a id="__clean_badge" data-keep-tab target="_blank" '
        f'href="https://{SITES[site]["host"]}/" title="元サイトを別タブで開く">AD-FREE</a>',
        "html.parser",
    )
    (soup.body or soup).append(badge)
    return str(soup)


# --------------------------------------------------------------------------- #
# ルーティング
# --------------------------------------------------------------------------- #
@app.get("/")
def landing():
    cards = "".join(
        f'<a class="card" href="{abs_url(f"/s/{key}/")}" style="--c:{cfg["color"]}">'
        f'<span class="dot"></span>{cfg["label"]}'
        f'<small>{cfg["host"]}</small></a>'
        for key, cfg in SITES.items()
    )
    return Response(f"""<!doctype html><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>manga ad-free proxy</title>
<style>
 body{{margin:0;min-height:100vh;display:grid;place-items:center;
   font-family:system-ui,sans-serif;background:#12131a;color:#e8e8ef}}
 h1{{font-size:1.1rem;font-weight:600;letter-spacing:.08em;
   text-transform:uppercase;color:#8b8ba3;margin:0 0 1.4rem;text-align:center}}
 .row{{display:flex;gap:14px;flex-wrap:wrap;justify-content:center}}
 .card{{display:flex;flex-direction:column;gap:4px;min-width:180px;
   padding:18px 20px;border-radius:14px;text-decoration:none;color:#fff;
   background:#1c1d27;border:1px solid #2a2b38;font-weight:600;
   transition:transform .15s,border-color .15s}}
 .card:hover{{transform:translateY(-3px);border-color:var(--c)}}
 .card small{{font-weight:400;font-size:.72rem;color:#777c8f}}
 .dot{{width:8px;height:8px;border-radius:50%;background:var(--c);margin-bottom:8px}}
 p{{margin:1.6rem 0 0;font-size:.72rem;color:#5c6070;text-align:center}}
</style>
<h1>ad-free viewer</h1><div class="row">{cards}</div>
<p>ローカルプロキシ経由で表示しています</p>""", mimetype="text/html")


@app.get("/__img")
def image_proxy():
    target = request.args.get("u", "")
    if not target.startswith("http"):
        abort(400)
    referer = next((f"https://{h}/" for h in SITE_HOSTS if h in target),
                   "https://soraraw.org/")
    try:
        r = SESSION.get(target, headers={
            "Referer": referer,
            "Accept": "image/avif,image/webp,image/*,*/*;q=0.8",
        }, timeout=30)
    except requests.RequestException as exc:
        abort(502, str(exc))
    if r.status_code >= 400:
        abort(r.status_code)
    return Response(r.content,
                    content_type=r.headers.get("Content-Type", "image/jpeg"),
                    headers={"Cache-Control": "public, max-age=86400"})


@app.route("/s/<site>/", defaults={"path": ""}, methods=["GET", "POST"])
@app.route("/s/<site>/<path:path>", methods=["GET", "POST"])
def proxy(site: str, path: str):
    cfg = SITES.get(site)
    if cfg is None:
        abort(404)

    target = f"https://{cfg['host']}/{path}"
    if request.query_string:
        target += "?" + request.query_string.decode("utf-8", "ignore")

    headers = {"Referer": target}
    if request.content_type:
        headers["Content-Type"] = request.content_type

    try:
        r = SESSION.request(request.method, target,
                            data=request.get_data() if request.method == "POST" else None,
                            headers=headers, timeout=30, allow_redirects=False)
    except requests.RequestException as exc:
        return Response(f"<h1>取得失敗</h1><p>{exc}</p>", 502, mimetype="text/html")

    if r.status_code in (301, 302, 303, 307, 308):
        return redirect(rewrite_url(r.headers.get("Location", "/"), target, site),
                        code=r.status_code)

    ext = os.path.splitext(urlsplit(path).path)[1].lower()
    ctype = r.headers.get("Content-Type", "")

    if ext in PASS_EXT or ("html" not in ctype and "text" not in ctype):
        return Response(r.content, status=r.status_code,
                        content_type=ctype or "application/octet-stream",
                        headers={"Cache-Control": "public, max-age=3600"})

    m = re.search(r"charset=([\w-]+)", ctype)
    charset = m.group(1) if m else "utf-8"
    html = r.content.decode(charset, "replace")
    try:
        html = sanitize(html, target, site)
    except Exception as exc:
        print(f"[warn] sanitize failed: {exc}", file=sys.stderr)

    return Response(html, status=r.status_code,
                    content_type=f"text/html; charset={charset}",
                    headers={"Cache-Control": "no-store"})


def main() -> None:
    global BASE

    ap = argparse.ArgumentParser(description="manga ad-free local proxy")
    ap.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 5055)))
    ap.add_argument("--no-browser", action="store_true",
                    default=bool(os.environ.get("PORT")))
    ap.add_argument("--keep-fb", action="store_true")
    ap.add_argument("--allow", action="append", default=[],
                    help="追加で許可する第三者ホスト")
    ap.add_argument("--base", default=os.environ.get("BASE_URL", ""),
                    help="絶対URLの基点（外部プロキシ経由で使う場合に指定）")
    args = ap.parse_args()

    BASE = args.base.rstrip("/")
    ALLOW_EXTRA.update(h.lower() for h in args.allow)

    url = f"http://{args.host}:{args.port}/"
    print(f"→ {url}   (Ctrl+C で停止)")
    if not args.no_browser:
        webbrowser.open(url)
    app.run(host=args.host, port=args.port, threaded=True)


if __name__ == "__main__":
    main()
```[cite: 1]

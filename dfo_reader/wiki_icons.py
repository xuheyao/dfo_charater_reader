"""Lazy, attributed original DFO Wiki icons, independent of native game pixels.

The Semantic MediaWiki Has icon property binds the exact skill page to a file.
The application-facing functions read existing validated references offline by
default. Online fetching is available only through an explicit opt-in. Run
these methods on the existing reader worker, never on the GUI thread.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
from threading import RLock
import time
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .contracts import ThumbnailCell

HOSTS = ("wiki.dfo.world", "wiki.dfo-world.com")
MAX_METADATA_BYTES = 2 * 1024 * 1024
MAX_ICON_BYTES = 1024 * 1024
MAX_ICON_SIDE = 256
MAX_REQUESTS = 128
BATCH_SIZE = 12  # This Wiki's SMW query-size limit is lower than MediaWiki's title limit.
CACHE_ENTRIES = 512
CACHE_BYTES = 64 * 1024 * 1024
CACHE_TTL = 7 * 24 * 3600
NEGATIVE_TTL = 120
_SHA1 = re.compile(r"[a-f0-9]{40}\Z")


def _title(value):
    value = unquote(str(value)).replace("_", " ").strip()
    if not value or len(value) > 240 or any(c in value for c in "[]{}|<>\n\r") or any(ord(c) < 32 for c in value):
        raise ValueError("技能頁面名稱不完整，未猜測圖示。")
    return value


def _key(value):
    return " ".join(_title(value).split()).casefold()


def _source_url(url, *, image=False):
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in HOSTS or parsed.username or parsed.password or parsed.port not in (None, 443):
        raise ValueError("圖示來源不是已指定的 DFO Wiki。")
    if image and not parsed.path.startswith("/images/"):
        raise ValueError("未取得 Wiki 原始圖示 URL。")
    return url


def skill_page_url(title, page_url=""):
    """Validate source identity and canonicalize the legacy public Wiki host."""
    title = _title(title)
    if page_url:
        parsed = urlparse(str(page_url))
        if parsed.scheme not in ("http", "https") or parsed.hostname not in HOSTS or parsed.username or parsed.password:
            raise ValueError("技能頁面不是已指定的 DFO Wiki。")
        page_title = (unquote(parsed.path[len("/view/"):]) if parsed.path.startswith("/view/") else
                      parse_qs(parsed.query).get("title", [""])[0])
        if _key(page_title) != _key(title):
            raise ValueError("技能名稱與記錄的 Wiki 頁面不一致，未套用其他技能圖示。")
    return "https://" + HOSTS[0] + "/view/" + quote(title.replace(" ", "_"), safe="/():,'-")


class _WikiRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        _source_url(newurl)
        return super().redirect_request(request, fp, code, message, headers, newurl)


def _fetch(url, limit):
    _source_url(url)
    request = Request(url, headers={"User-Agent": "Mozilla/5.0 DFOReader/0.6.2", "Accept": "application/json,image/png"})
    with build_opener(_WikiRedirect()).open(request, timeout=8) as response:
        _source_url(response.url)
        if int(response.headers.get("Content-Length", "0")) > limit:
            raise ValueError("Wiki 回應超過單次讀取上限。")
        raw = response.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("Wiki 回應超過單次讀取上限。")
        return raw


def _progress(callback, message):
    if callback:
        callback(message)


class WikiIconProvider:
    """Bounded per-user reference cache; never writes to a game installation."""
    def __init__(self, cache_dir=None, *, fetch=None, clock=None, allow_network=False):
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".cache"))
        self.cache_dir = Path(cache_dir) if cache_dir is not None else base / "DFOReader/wiki-icon-cache-v1"
        self._fetch = fetch or _fetch
        self._clock = clock or time.time
        self.allow_network = bool(allow_network)
        self._records = {}
        self._lock = RLock()

    def _path(self, title):
        return self.cache_dir / (hashlib.sha256(_key(title).encode()).hexdigest() + ".json")

    def _record_valid(self, row, title):
        if (not isinstance(row, dict) or row.get("schema") != 1 or _key(row.get("title", "")) != _key(title)
                or not isinstance(row.get("checked_at"), (int, float))):
            return False
        if row.get("status") != "ok":
            return row.get("status") == "unavailable"
        skill_page_url(title, row["page_url"])
        _source_url(row["image_url"], image=True)
        return (row.get("source_kind") == "wiki_reference_icon" and row.get("file_title", "").startswith("File:")
                and _SHA1.fullmatch(row.get("sha1", "")) is not None
                and isinstance(row.get("width"), int) and isinstance(row.get("height"), int)
                and isinstance(row.get("size_bytes"), int) and 0 < row["size_bytes"] <= MAX_ICON_BYTES
                and 0 < row["width"] <= MAX_ICON_SIDE and 0 < row["height"] <= MAX_ICON_SIDE)

    def _load(self, title):
        key = _key(title)
        row = self._records.get(key)
        if row is not None:
            return row
        try:
            path = self._path(title)
            if path.stat().st_size > 32768:
                return None
            row = json.loads(path.read_text(encoding="utf-8"))
            if self._record_valid(row, title):
                self._records[key] = row
                return row
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return None

    def _save(self, row):
        self._records[_key(row["title"])] = row
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            target = self._path(row["title"])
            temporary = target.with_suffix(".tmp")
            temporary.write_text(json.dumps(row, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temporary.replace(target)
        except OSError:
            # A read-only cache cannot prevent a valid reference from displaying.
            pass

    def _json(self, parameters):
        error = None
        for host in HOSTS:
            try:
                raw = self._fetch("https://" + host + "/api.php?" + urlencode(dict(parameters, format="json")), MAX_METADATA_BYTES)
                result = json.loads(raw)
                if not isinstance(result, dict) or "error" in result:
                    raise ValueError("Wiki metadata API 未提供可核對資料。")
                return result
            except (OSError, ValueError) as exc:
                error = exc
        raise ValueError("Wiki 參考暫時無法讀取：" + str(error))

    def _batch(self, requests):
        titles = [title for title, _ in requests]
        query = " OR ".join("[[" + title + "]]" for title in titles) + "|?Has icon|limit=" + str(BATCH_SIZE)
        semantic = self._json({"action": "ask", "query": query}).get("query", {})
        if not isinstance(semantic, dict):
            raise ValueError("Wiki 技能圖示 metadata 結構無法核對。")
        results = semantic.get("results", {})
        if not isinstance(results, dict) or not all(isinstance(row, dict) for row in results.values()):
            raise ValueError("Wiki 技能圖示 metadata 結構無法核對。")
        candidates = {}
        for title in titles:
            rows = [row for row in results.values() if _key(row.get("fulltext", "")) == _key(title)]
            if len(rows) != 1 or rows[0].get("namespace") != 0 or str(rows[0].get("exists")) != "1":
                continue
            page = rows[0]
            files = page.get("printouts", {}).get("Has icon", [])
            if len(files) != 1 or files[0].get("namespace") != 6 or str(files[0].get("exists")) != "1":
                continue
            file_title = files[0].get("fulltext", "")
            if not file_title.startswith("File:") or any(c in file_title for c in "|[]\r\n"):
                continue
            page_url = skill_page_url(title, page.get("fullurl", ""))
            candidates[title] = (file_title, page_url)
        requested = sorted({name for pair in candidates.items() for name in (pair[0], pair[1][0])})
        info = self._json({"action": "query", "prop": "info|imageinfo", "inprop": "url", "iiprop": "url|sha1|size|mime",
                           "titles": "|".join(requested)}) if requested else {}
        query_info = info.get("query", {})
        if not isinstance(query_info, dict) or not isinstance(query_info.get("pages", {}), dict):
            raise ValueError("Wiki 原圖 metadata 結構無法核對。")
        pages = {_key(row.get("title", "")): row for row in query_info.get("pages", {}).values() if isinstance(row, dict)}
        now = self._clock()
        for title in titles:
            row = {"schema": 1, "title": title, "status": "unavailable", "checked_at": now,
                   "reason": "命名技能頁面未提供唯一且可讀的 Has icon 原圖參考，未猜測其他圖示。"}
            if title in candidates:
                file_title, page_url = candidates[title]
                page = pages.get(_key(title), {})
                file_page = pages.get(_key(file_title), {})
                images = file_page.get("imageinfo", [])
                if page.get("ns") == 0 and page.get("pageid", -1) > 0 and len(images) == 1:
                    image = images[0]
                    if (image.get("mime") == "image/png" and _SHA1.fullmatch(image.get("sha1", ""))
                            and 0 < image.get("size", 0) <= MAX_ICON_BYTES
                            and 0 < image.get("width", 0) <= MAX_ICON_SIDE and 0 < image.get("height", 0) <= MAX_ICON_SIDE):
                        row.update(status="ok", source_kind="wiki_reference_icon", page_url=page_url,
                                   page_id=page["pageid"], page_revision=page.get("lastrevid"),
                                   file_title=file_title, image_url=_source_url(image["url"], image=True),
                                   sha1=image["sha1"], width=image["width"], height=image["height"],
                                   size_bytes=image["size"], binding="Semantic MediaWiki Has icon", semantic_query_hash=semantic.get("meta", {}).get("hash", ""))
                        row.pop("reason", None)
            self._save(row)

    def prepare_references(self, requests, *, progress=None, allow_network=None):
        """Prepare bounded references, with an explicit read-only cache mode."""
        allow_network = self.allow_network if allow_network is None else bool(allow_network)
        valid, diagnostics = {}, []
        for number, (title, url) in enumerate(requests):
            if number >= MAX_REQUESTS:
                diagnostics.append("本次僅處理 128 個技能圖示參考。")
                break
            try:
                title = _title(title)
                valid[_key(title)] = (title, skill_page_url(title, url))
            except ValueError as exc:
                diagnostics.append(str(exc))
        with self._lock:
            if not allow_network:
                _progress(progress, "讀取已保存的圖示參考；不連線查詢…")
                missing = sum(not (self._load(title) or {}).get("status") == "ok" for title, _ in valid.values())
                if missing:
                    diagnostics.append(f"本機快取尚無 {missing} 項可用參考；線上查詢已停用。")
                return tuple(diagnostics)
            pending = []
            for title, url in valid.values():
                cached = self._load(title)
                ttl = CACHE_TTL if cached and cached.get("status") == "ok" else NEGATIVE_TTL
                if cached is None or (self._clock() >= cached.get("retry_after", 0) and self._clock() - cached.get("checked_at", 0) > ttl):
                    pending.append((title, url))
            for start in range(0, len(pending), BATCH_SIZE):
                batch = pending[start:start + BATCH_SIZE]
                _progress(progress, f"核對 Wiki 技能圖示參考 {start + 1}–{start + len(batch)}/{len(pending)}…")
                try:
                    self._batch(batch)
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    diagnostics.append(str(exc))
                    for title, _ in batch:
                        stale = self._load(title)
                        if stale and stale.get("status") == "ok":
                            self._save({**stale, "retry_after": self._clock() + NEGATIVE_TTL})
                            continue
                        self._save({"schema": 1, "title": title, "status": "unavailable", "checked_at": self._clock(), "reason": str(exc)})
            self._prune()
        return tuple(diagnostics)

    def _prune(self):
        try:
            for suffix, limit in (("*.json", CACHE_ENTRIES), ("*.png", CACHE_ENTRIES)):
                paths = sorted(self.cache_dir.glob(suffix), key=lambda path: path.stat().st_mtime, reverse=True)
                total = 0
                for index, path in enumerate(paths):
                    total += path.stat().st_size
                    if index >= limit or total > CACHE_BYTES:
                        path.unlink()
            while len(self._records) > CACHE_ENTRIES:
                self._records.pop(next(iter(self._records)))
        except OSError:
            pass

    def reference_icon(self, title, *, page_url="", progress=None, allow_network=None):
        allow_network = self.allow_network if allow_network is None else bool(allow_network)
        try:
            title = _title(title)
            url = skill_page_url(title, page_url)
        except ValueError as exc:
            return ThumbnailCell(str(title), str(title), status="unavailable", icon_kind="wiki_reference_icon", notes=(str(exc),))
        if allow_network:
            self.prepare_references(((title, url),), progress=progress, allow_network=True)
        else:
            _progress(progress, "讀取本機已快取參考圖示：" + title)
        with self._lock:
            row = self._load(title)
            if not row or row.get("status") != "ok":
                notes = (((row or {}).get("reason", "尚無可核對的 Wiki 技能圖示。"),) if allow_network else
                         ("線上圖示查詢已停用；本機快取尚無此技能的可用參考圖示。",)
                         + (("先前線上參考診斷：" + str(row["reason"]),) if row and row.get("reason") else ()))
                return ThumbnailCell(title, title, status="unavailable", icon_kind="wiki_reference_icon", source_paths=(url,),
                                     notes=notes)
            _progress(progress, ("讀取 Wiki 技能圖示：" if allow_network else "讀取已快取的參考圖示：") + title)
            try:
                from PIL import Image
                # The server's SHA-1 binds the original encoded file; decoded RGBA is separate.
                icon_path = self.cache_dir / (row["sha1"] + ".png")
                raw = icon_path.read_bytes() if icon_path.is_file() and icon_path.stat().st_size <= MAX_ICON_BYTES else b""
                if hashlib.sha1(raw).hexdigest() != row["sha1"]:
                    if not allow_network:
                        raise ValueError("本機參考圖示檔案缺少或摘要不符；線上查詢已停用，未下載替代圖片。")
                    raw = self._fetch(row["image_url"], MAX_ICON_BYTES)
                if len(raw) != row["size_bytes"] or hashlib.sha1(raw).hexdigest() != row["sha1"] or not raw.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise ValueError("Wiki 原圖尺寸／檔案摘要已變更，未使用不一致圖示。")
                if len(raw) < 24 or (int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")) != (row["width"], row["height"]):
                    raise ValueError("Wiki PNG 原始畫布尺寸與 metadata 不符，未解碼超限圖片。")
                with Image.open(BytesIO(raw)) as image:
                    if image.size != (row["width"], row["height"]) or getattr(image, "n_frames", 1) != 1:
                        raise ValueError("Wiki 圖示不是已核對尺寸的單張原始 PNG。")
                    image.load()
                    pixels = image.convert("RGBA")
                if allow_network:
                    try:
                        self.cache_dir.mkdir(parents=True, exist_ok=True)
                        icon_path.write_bytes(raw)
                    except OSError:
                        pass
                stamp = datetime.fromtimestamp(row["checked_at"], timezone.utc).isoformat()
                return ThumbnailCell(title, title, pixels, "ok", (row["page_url"], row["image_url"], str(icon_path)),
                    icon_kind="wiki_reference_icon", notes=(
                        "DFO Wiki 技能參考圖示（非原生 IMG 索引驗證）；原始 PNG 未重製、改色或正規化。",
                        f"頁面 {row['page_id']} / revision {row.get('page_revision')}；{row['file_title']}；{row['binding']}。",
                        "Wiki 原圖 SHA-1: " + row["sha1"], "原圖 SHA-256: " + hashlib.sha256(raw).hexdigest(),
                        "由既有快取離線讀取，未連線更新；本機遊戲圖示仍優先。" if not allow_network else "經明確允許的線上參考查詢。",
                        "技能介紹：" + row["page_url"] + "#Description",
                        "參考核對時間：" + stamp, "圖示身份不代表原生 K 位置、技能編排或播放時序。"))
            except (OSError, ValueError, KeyError, OverflowError) as exc:
                return ThumbnailCell(title, title, status="unavailable", source_paths=(row["page_url"], row["image_url"]),
                                     icon_kind="wiki_reference_icon", notes=(str(exc),))


_PROVIDERS = {}
_PROVIDER_LOCK = RLock()


def _provider(cache_dir):
    key = str(Path(cache_dir).resolve()) if cache_dir is not None else "default"
    with _PROVIDER_LOCK:
        if key not in _PROVIDERS:
            _PROVIDERS[key] = WikiIconProvider(cache_dir)
        return _PROVIDERS[key]


def prepare_references(requests, *, progress=None, cache_dir=None, allow_network=False):
    return _provider(cache_dir).prepare_references(requests, progress=progress, allow_network=allow_network)


def reference_icon(skill_title, *, page_url="", progress=None, cache_dir=None, allow_network=False):
    return _provider(cache_dir).reference_icon(skill_title, page_url=page_url, progress=progress, allow_network=allow_network)

import re
import threading
from urllib.parse import urlparse
import requests

from i18n import tr
from utils import make_chapter_entry, sanitize_folder_name, sleep_interruptible
from sites.base import BaseSiteProvider

MANGADEX_DOMAINS = ["mangadex.org"]
MANGADEX_API_BASE = "https://api.mangadex.org"
MANGADEX_UUID_RE = re.compile(
    r'([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})',
    re.IGNORECASE
)


def _extract_mangadex_uuid(url: str, segment: str = "") -> str:
    path = urlparse(url).path
    if segment:
        m = re.search(
            rf'/{re.escape(segment)}/([0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}})',
            path,
            re.IGNORECASE
        )
        if m:
            return m.group(1).lower()
    m_any = MANGADEX_UUID_RE.search(path)
    return m_any.group(1).lower() if m_any else ""


def _pick_mangadex_title(attributes: dict) -> str:
    if not isinstance(attributes, dict):
        return ""
    title_map = attributes.get("title") or {}
    if isinstance(title_map, dict):
        for lang in ("en", "ja-ro", "uk", "ru", "ja", "ko", "zh"):
            val = (title_map.get(lang) or "").strip()
            if val:
                return val
        for val in title_map.values():
            if isinstance(val, str) and val.strip():
                return val.strip()

    alt_titles = attributes.get("altTitles") or []
    if isinstance(alt_titles, list):
        for lang in ("en", "ja-ro", "uk", "ru"):
            for item in alt_titles:
                if isinstance(item, dict) and item.get(lang):
                    return str(item[lang]).strip()
    return ""


def _mangadex_api_get(
    session: requests.Session,
    endpoint_url: str,
    params: dict | list | None = None,
    on_log=None,
    stop_event: threading.Event | None = None
) -> dict | None:
    headers = {
        "User-Agent": "MangaDownloader/1.0 (Python requests)",
        "Accept": "application/json",
        "Referer": None,
    }
    last_err = ""
    for attempt in range(4):
        if stop_event and stop_event.is_set():
            return None
        try:
            resp = session.get(endpoint_url, params=params, headers=headers, timeout=20)
            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After") or resp.headers.get("X-RateLimit-Retry-After")
                try:
                    wait_sec = max(2.0, min(float(retry_after), 30.0))
                except (TypeError, ValueError):
                    wait_sec = 3.0 * (attempt + 1)
                if on_log:
                    on_log(tr("log_mangadex_rate_limit", sec=int(round(wait_sec))), "warn")
                sleep_interruptible(wait_sec, stop_event)
                continue
            if resp.status_code >= 400:
                last_err = f"HTTP {resp.status_code}: {resp.text[:160].strip()}"
                if resp.status_code in (400, 403, 404):
                    break
                sleep_interruptible(0.8 * (attempt + 1), stop_event)
                continue
            return resp.json()
        except Exception as e:
            last_err = str(e)
            if attempt < 3:
                sleep_interruptible(0.8 * (attempt + 1), stop_event)

    if on_log and last_err:
        on_log(tr("log_mangadex_api_err", err=last_err), "error")
    return None


class MangaDexProvider(BaseSiteProvider):
    name = "mangadex"
    uses_browser = False
    download_workers = 5

    def matches(self, url: str) -> bool:
        netloc = urlparse(url).netloc.lower()
        return any(netloc == d or netloc.endswith("." + d) for d in MANGADEX_DOMAINS)

    def is_chapter_url(self, url: str) -> bool:
        path = urlparse(url).path.lower()
        return bool(re.search(r'/chapter/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', path))

    def parse_slugs(self, url: str) -> tuple[str, str]:
        parsed = urlparse(url)
        parts = [p for p in parsed.path.strip('/').split('/') if p]
        ch_id = _extract_mangadex_uuid(url, "chapter")
        if ch_id:
            return "mangadex", f"id-{ch_id[:8]}"
        manga_slug = parts[2] if len(parts) >= 3 and parts[0].lower() == "title" else (parts[1] if len(parts) >= 2 else "mangadex")
        return sanitize_folder_name(manga_slug), "chapter"

    def resolve_chapter_metadata(
        self,
        session: requests.Session,
        ch_url: str,
        manga_slug: str,
        chapter_slug: str,
        has_manga_override: bool,
        has_chapter_override: bool,
        stop_event: threading.Event | None = None
    ) -> tuple[str, str]:
        if has_manga_override and has_chapter_override:
            return manga_slug, chapter_slug

        chapter_id = _extract_mangadex_uuid(ch_url, "chapter")
        if not chapter_id:
            return manga_slug, chapter_slug

        payload = _mangadex_api_get(
            session,
            f"{MANGADEX_API_BASE}/chapter/{chapter_id}",
            params=[("includes[]", "manga")],
            stop_event=stop_event
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
            return (
                manga_slug if has_manga_override else "mangadex",
                chapter_slug if has_chapter_override else f"id-{chapter_id[:8]}",
            )

        ch_data = payload["data"]
        attrs = ch_data.get("attributes") or {}
        vol = str(attrs.get("volume") or "1").strip() or "1"
        ch_num = str(attrs.get("chapter") or "0").strip() or "0"
        resolved_ch = f"v{vol}-c{ch_num}"

        resolved_manga = ""
        for rel in ch_data.get("relationships") or []:
            if isinstance(rel, dict) and rel.get("type") == "manga":
                title = _pick_mangadex_title(rel.get("attributes") or {})
                if title:
                    resolved_manga = sanitize_folder_name(title)
                    break
                if rel.get("id"):
                    resolved_manga = sanitize_folder_name(str(rel["id"]))

        return (
            manga_slug if has_manga_override else (resolved_manga or "mangadex"),
            chapter_slug if has_chapter_override else resolved_ch,
        )

    def _fetch_manga_slug(
        self,
        session: requests.Session,
        url: str,
        manga_id: str,
        stop_event: threading.Event | None = None
    ) -> str:
        parts = [p for p in urlparse(url).path.strip('/').split('/') if p]
        if len(parts) >= 3 and parts[0].lower() == "title" and parts[2].strip():
            return sanitize_folder_name(parts[2].strip())

        if manga_id:
            data = _mangadex_api_get(session, f"{MANGADEX_API_BASE}/manga/{manga_id}", stop_event=stop_event)
            if isinstance(data, dict) and isinstance(data.get("data"), dict):
                title = _pick_mangadex_title(data["data"].get("attributes") or {})
                if title:
                    return sanitize_folder_name(title)

        return sanitize_folder_name(manga_id or "mangadex")

    def extract_chapters(
        self,
        page,
        url: str,
        on_log=None,
        stop_event: threading.Event | None = None,
        session: requests.Session | None = None
    ) -> list[dict]:
        def log(msg, level="info"):
            if on_log:
                on_log(msg, level)

        active_session = session or requests.Session()
        manga_id = _extract_mangadex_uuid(url, "title")
        if not manga_id:
            log(tr("log_no_chapters"), "error")
            return []

        log(tr("log_goto_title", url=url), "info")
        log(tr("log_mangadex_api_chapters"), "info")

        manga_slug = self._fetch_manga_slug(active_session, url, manga_id, stop_event=stop_event)

        chapters_list: list[dict] = []
        seen_ids: set[str] = set()
        limit = 500
        offset = 0

        while True:
            if stop_event and stop_event.is_set():
                log(tr("log_scan_stopped"), "warn")
                break

            params = [
                ("limit", str(limit)),
                ("offset", str(offset)),
                ("includes[]", "scanlation_group"),
                ("includes[]", "user"),
                ("contentRating[]", "safe"),
                ("contentRating[]", "suggestive"),
                ("contentRating[]", "erotica"),
                ("contentRating[]", "pornographic"),
                ("order[volume]", "asc"),
                ("order[chapter]", "asc"),
            ]
            payload = _mangadex_api_get(
                active_session,
                f"{MANGADEX_API_BASE}/manga/{manga_id}/feed",
                params=params,
                on_log=on_log,
                stop_event=stop_event
            )
            if not isinstance(payload, dict) or payload.get("result") != "ok":
                break

            items = payload.get("data") or []
            if not items:
                break

            for item in items:
                if not isinstance(item, dict):
                    continue
                ch_id = str(item.get("id") or "").strip()
                if not ch_id or ch_id in seen_ids:
                    continue

                attrs = item.get("attributes") or {}
                if attrs.get("externalUrl") or attrs.get("pages") == 0:
                    continue

                seen_ids.add(ch_id)
                vol = str(attrs.get("volume") or "1").strip() or "1"
                ch_num = str(attrs.get("chapter") or "0").strip() or "0"
                lang = (attrs.get("translatedLanguage") or "unk").upper()

                group_names = []
                uploader_name = ""
                for rel in item.get("relationships") or []:
                    if not isinstance(rel, dict):
                        continue
                    rel_type = rel.get("type")
                    rel_attrs = rel.get("attributes") or {}
                    if rel_type == "scanlation_group" and rel_attrs.get("name"):
                        group_names.append(str(rel_attrs["name"]).strip())
                    elif rel_type == "user" and rel_attrs.get("username") and not uploader_name:
                        uploader_name = str(rel_attrs["username"]).strip()

                if group_names:
                    translator_label = " & ".join(group_names)
                elif uploader_name:
                    translator_label = uploader_name
                else:
                    translator_label = "No Group"

                team_name = f"[{lang}] {translator_label}"
                ch_url = f"https://mangadex.org/chapter/{ch_id}"

                entry = make_chapter_entry(vol, ch_num, ch_url, bid="", team=team_name)
                entry["manga_slug"] = manga_slug
                entry["chapter_slug"] = f"v{vol}-c{ch_num}"
                chapters_list.append(entry)

            total = int(payload.get("total") or 0)
            offset += len(items)
            if offset >= total:
                break

            sleep_interruptible(0.25, stop_event)

        chapters_list.sort(key=lambda x: (x['vol_float'], x['num_float'], x['team']))
        return chapters_list

    def extract_images(
        self,
        page,
        url: str,
        on_new_image=None,
        on_total_pages=None,
        on_log=None,
        stop_event: threading.Event | None = None,
        session: requests.Session | None = None
    ) -> list[str]:
        def log(msg, level="info"):
            if on_log:
                on_log(msg, level)

        active_session = session or requests.Session()
        chapter_id = _extract_mangadex_uuid(url, "chapter")
        if not chapter_id:
            return []

        log(tr("log_goto_chapter", url=url), "info")
        log(tr("log_getting_pages"), "info")

        payload = _mangadex_api_get(
            active_session,
            f"{MANGADEX_API_BASE}/at-home/server/{chapter_id}",
            on_log=on_log,
            stop_event=stop_event
        )
        if not isinstance(payload, dict) or payload.get("result") != "ok":
            return []

        base_url = (payload.get("baseUrl") or "").rstrip("/")
        ch_obj = payload.get("chapter") or {}
        ch_hash = (ch_obj.get("hash") or "").strip()
        files = ch_obj.get("data") or []

        if not base_url or not ch_hash or not isinstance(files, list) or not files:
            return []

        images = [f"{base_url}/data/{ch_hash}/{fname}" for fname in files if fname]
        if images:
            log(tr("log_mangadex_api_pages", count=len(images)), "success")
            if on_total_pages:
                on_total_pages(len(images))
            if on_new_image:
                for idx, img_url in enumerate(images, 1):
                    if stop_event and stop_event.is_set():
                        break
                    on_new_image(idx, img_url)

        return images
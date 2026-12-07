import re
import time
import threading
from urllib.parse import urlparse
import requests

from i18n import tr
from utils import make_chapter_entry
from browser import (
    is_page_disconnected_error,
    wait_for_cloudflare_check,
    bypass_age_warning,
    sync_session_cookies,
)
from sites.base import BaseSiteProvider

MADARA_KEYWORDS = [
    "manga18fx",
    "webtoon.xyz"
]

BAD_IMAGE_KEYWORDS = [
    'logo', 'icon', 'avatar', 'loader', 'spinner',
    'banner', 'ads.', 'data:image', '/175x', '/193x', '/110x'
]

ATOMIC_SCAN_AND_SCROLL_MADARA_JS = r"""
const doScroll = arguments[0];
const prevY = window.scrollY;
const prevHeight = document.body ? document.body.scrollHeight : 0;

function resolveUrl(raw) {
    if (!raw) return '';
    raw = raw.trim();
    if (!raw || raw.startsWith('data:')) return '';
    try {
        return new URL(raw, document.baseURI).href;
    } catch (e) {
        return raw;
    }
}

let imgNodes = [];
const readerContainers = document.querySelectorAll(
    '.reading-content, .read-content, .chapter-content, .chapter-c, #chapter-content, .page-break'
);
if (readerContainers.length > 0) {
    readerContainers.forEach(c => {
        c.querySelectorAll('img').forEach(img => imgNodes.push(img));
    });
} else {
    imgNodes = Array.from(document.querySelectorAll('img')).filter(img =>
        !img.closest('header, footer, nav, aside, .sidebar, .widget, .related-manga, .c-related, .manga-discussion')
    );
}

const imgs = imgNodes.map(img => {
    if (img.complete && img.naturalWidth > 0 && img.naturalWidth < 300) return '';
    const raw = img.getAttribute('data-src')
        || img.getAttribute('data-lazy-src')
        || img.getAttribute('data-original')
        || img.getAttribute('data-lazy')
        || img.getAttribute('data-url')
        || img.getAttribute('src')
        || '';
    return resolveUrl(raw);
}).filter(Boolean);

if (doScroll) {
    window.scrollBy(0, Math.max(Math.round(window.innerHeight * 1.2), 800));
}

return {
    imgs: imgs,
    prevY: prevY,
    newY: window.scrollY,
    prevHeight: prevHeight,
    newHeight: document.body ? document.body.scrollHeight : 0
};
"""


def _set_madara_load_mode(page, enabled: bool):
    try:
        if enabled:
            page.set.load_mode.eager()
        else:
            page.set.load_mode.normal()
    except Exception:
        pass


def _extract_madara_instant(page) -> list[str]:
    """Миттєво дістає всі URL сторінок із DOM на manga18fx.com та webtoon.xyz без скролу."""
    try:
        raw_srcs = page.run_js(r"""
            function resolveUrl(raw) {
                if (!raw) return '';
                raw = raw.trim();
                if (!raw || raw.startsWith('data:')) return '';
                try {
                    return new URL(raw, document.baseURI).href;
                } catch (e) {
                    return raw;
                }
            }

            let imgNodes = [];
            const readerContainers = document.querySelectorAll(
                '.reading-content, .read-content, .chapter-content, .chapter-c, #chapter-content, .page-break'
            );
            if (readerContainers.length > 0) {
                readerContainers.forEach(c => {
                    c.querySelectorAll('img').forEach(img => imgNodes.push(img));
                });
            } else {
                const selects = Array.from(document.querySelectorAll('select')).filter(s =>
                    (s.innerText || '').toLowerCase().includes('chapter')
                );
                const allImgs = Array.from(document.querySelectorAll('img'));
                if (selects.length >= 2) {
                    const topNav = selects[0];
                    const bottomNav = selects[selects.length - 1];
                    imgNodes = allImgs.filter(img =>
                        (topNav.compareDocumentPosition(img) & Node.DOCUMENT_POSITION_FOLLOWING) &&
                        (bottomNav.compareDocumentPosition(img) & Node.DOCUMENT_POSITION_PRECEDING)
                    );
                }
            }

            return imgNodes.map(img => {
                if (img.complete && img.naturalWidth > 0 && img.naturalWidth < 300) return '';
                const raw = img.getAttribute('data-src')
                    || img.getAttribute('data-lazy-src')
                    || img.getAttribute('data-original')
                    || img.getAttribute('data-lazy')
                    || img.getAttribute('data-url')
                    || img.getAttribute('src')
                    || '';
                return resolveUrl(raw);
            }).filter(Boolean);
        """) or []
    except Exception as e:
        if is_page_disconnected_error(e):
            raise
        raw_srcs = []

    images = []
    for src in raw_srcs:
        src = src.strip()
        if src.startswith('//'):
            src = 'https:' + src
        if src.startswith('http') and src not in images:
            src_lower = src.lower()
            if not any(bad in src_lower for bad in BAD_IMAGE_KEYWORDS):
                images.append(src)
    return images


class MadaraProvider(BaseSiteProvider):
    name = "madara"
    uses_browser = True
    download_workers = 10

    def matches(self, url: str) -> bool:
        netloc = urlparse(url).netloc.lower()
        return any(kw in netloc for kw in MADARA_KEYWORDS)

    def is_chapter_url(self, url: str) -> bool:
        return "/chapter-" in urlparse(url).path.lower()

    def parse_slugs(self, url: str) -> tuple[str, str]:
        parts = [p for p in urlparse(url).path.strip('/').split('/') if p]
        if parts and parts[0].lower() in ('manga', 'read', 'webtoon', 'manhwa', 'manhua'):
            manga_slug = parts[1] if len(parts) > 1 else "manga"
            raw_ch = parts[2].lower() if len(parts) > 2 else "chapter-1"
            match = re.search(r'chapter-([\d]+(?:[\.-]\d+)?)', raw_ch)
            ch_num = match.group(1).replace('-', '.') if match else "1"
            return manga_slug, f"v1-c{ch_num}"
        manga_slug = parts[0] if parts else "manga"
        return manga_slug, "chapter"

    def build_direct_chapter_entry(self, url: str) -> dict:
        _, ch_slug = self.parse_slugs(url)
        ch_num = ch_slug.split("-c")[-1] if "-c" in ch_slug else ch_slug
        return make_chapter_entry("1", ch_num, url)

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

        _set_madara_load_mode(page, True)
        try:
            log(tr("log_goto_title", url=url), "info")
            try:
                page.get(url)
            except Exception as e:
                if is_page_disconnected_error(e):
                    raise
                log(tr("log_page_load_err", err=e), "error")
                return []

            if stop_event and stop_event.is_set():
                return []

            wait_for_cloudflare_check(page, on_log=on_log, stop_event=stop_event)
            bypass_age_warning(page)
            sync_session_cookies(page, session)
            time.sleep(1.0)
            bypass_age_warning(page)
            log(tr("log_madara_expand"), "info")

            for attempt in range(10):
                if stop_event and stop_event.is_set():
                    log(tr("log_scan_stopped"), "warn")
                    return []

                prev_count = 0
                try:
                    prev_count = page.run_js('return document.querySelectorAll(\'a[href*="/chapter-"]\').length;') or 0
                except Exception as e:
                    if is_page_disconnected_error(e):
                        raise

                clicked = False
                try:
                    clicked = page.run_js(r"""
                        function triggerClick(el) {
                            el.scrollIntoView({block: "center"});
                            ['mousedown', 'mouseup', 'click'].forEach(evtType => {
                                el.dispatchEvent(new MouseEvent(evtType, {bubbles: true, cancelable: true, view: window}));
                            });
                            if (typeof el.click === 'function') el.click();
                        }

                        const classSelectors = [
                            '.chapter-readmore',
                            '.c-chapter-readmore',
                            '.btn-readmore',
                            '.readmore-chap',
                            '[class*="readmore"]',
                            '[class*="show-more"]',
                            '[id*="readmore"]'
                        ];
                        for (const sel of classSelectors) {
                            const els = Array.from(document.querySelectorAll(sel));
                            for (const el of els) {
                                const style = window.getComputedStyle(el);
                                if (style.display !== 'none' && style.visibility !== 'hidden') {
                                    triggerClick(el);
                                    return true;
                                }
                            }
                        }

                        const allEls = Array.from(document.querySelectorAll('a, button, span, div, p, b, strong, li'));
                        for (const el of allEls) {
                            if (el.children.length > 2) continue;
                            const style = window.getComputedStyle(el);
                            if (style.display === 'none' || style.visibility === 'hidden') continue;

                            const rawTxt = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim().toLowerCase();
                            const beforeTxt = (window.getComputedStyle(el, '::before').content || '').replace(/["']/g, '').trim().toLowerCase();
                            const afterTxt = (window.getComputedStyle(el, '::after').content || '').replace(/["']/g, '').trim().toLowerCase();

                            if (rawTxt === 'show more' || rawTxt === 'show all' || beforeTxt === 'show more' || afterTxt === 'show more') {
                                triggerClick(el);
                                return true;
                            }
                        }
                        return false;
                    """)
                except Exception as e:
                    if is_page_disconnected_error(e):
                        raise
                    clicked = False

                if not clicked:
                    try:
                        btn = (
                            page.ele('@@tx():Show More', timeout=1)
                            or page.ele('css:.chapter-readmore, .c-chapter-readmore', timeout=1)
                        )
                        if btn:
                            btn.scroll.to_see()
                            time.sleep(0.2)
                            btn.click()
                            clicked = True
                    except Exception as e:
                        if is_page_disconnected_error(e):
                            raise

                if clicked:
                    log(tr("log_madara_show_more"), "success")
                    time.sleep(1.0)
                    try:
                        new_count = page.run_js('return document.querySelectorAll(\'a[href*="/chapter-"]\').length;') or 0
                        if new_count == prev_count and attempt >= 1:
                            break
                    except Exception as e:
                        if is_page_disconnected_error(e):
                            raise
                        break
                else:
                    break

            try:
                raw_links = page.run_js(r"""
                    return Array.from(document.querySelectorAll('a[href*="/chapter-"]'))
                        .map(a => ({ href: a.href || a.getAttribute('href') || '', text: (a.innerText || '').trim() }))
                        .filter(item => item.href);
                """) or []
            except Exception as e:
                if is_page_disconnected_error(e):
                    raise
                raw_links = []

            path_parts = [p for p in urlparse(url).path.strip('/').split('/') if p]
            manga_slug = ""
            if len(path_parts) >= 2 and path_parts[0].lower() in ('manga', 'read', 'webtoon', 'manhwa', 'manhua'):
                manga_slug = path_parts[1].lower()
            elif len(path_parts) >= 1:
                manga_slug = path_parts[0].lower()

            seen_urls = set()
            chapters_list = []

            for item in raw_links:
                href = item['href']
                if not href.startswith('http'):
                    href = f"{urlparse(url).scheme}://{urlparse(url).netloc}/{href.lstrip('/')}"

                clean_url = href.split('?')[0].rstrip('/')
                clean_lower = clean_url.lower()

                if manga_slug and f"/{manga_slug}/" not in clean_lower:
                    continue

                if clean_url in seen_urls:
                    continue
                seen_urls.add(clean_url)

                match = re.search(r'/chapter-([\d]+(?:[\.-]\d+)?)', clean_lower)
                if match:
                    ch_num = match.group(1).replace('-', '.')
                else:
                    txt_match = re.search(r'([\d]+(?:\.\d+)?)', item['text'])
                    ch_num = txt_match.group(1) if txt_match else "0"

                chapters_list.append(make_chapter_entry('1', ch_num, clean_url))
            bypass_age_warning(page)
            chapters_list.sort(key=lambda x: (x['vol_float'], x['num_float']))
            return chapters_list
        finally:
            _set_madara_load_mode(page, False)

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

        _set_madara_load_mode(page, True)
        try:
            log(tr("log_goto_chapter", url=url), "info")
            try:
                page.get(url)
            except Exception as e:
                if is_page_disconnected_error(e):
                    raise
                log(tr("log_reader_open_err", err=e), "error")
                return []

            if stop_event and stop_event.is_set():
                return []

            wait_for_cloudflare_check(page, on_log=on_log, stop_event=stop_event)
            bypass_age_warning(page)
            sync_session_cookies(page, session)

            for _ in range(10):
                if stop_event and stop_event.is_set():
                    return []
                time.sleep(0.15)
                instant_imgs = _extract_madara_instant(page)
                wait_for_cloudflare_check(page, on_log=on_log, stop_event=stop_event)
                bypass_age_warning(page)
                sync_session_cookies(page, session)
                if len(instant_imgs) >= 3:
                    log(tr("log_madara_instant_found", count=len(instant_imgs)), "success")
                    if on_total_pages:
                        on_total_pages(len(instant_imgs))
                    if on_new_image:
                        for idx, img_url in enumerate(instant_imgs, 1):
                            on_new_image(idx, img_url)
                    return instant_imgs

            images = []
            same_bottom = 0
            for _ in range(80):
                if stop_event and stop_event.is_set():
                    break
                try:
                    state = page.run_js(ATOMIC_SCAN_AND_SCROLL_MADARA_JS, True) or {}
                except Exception as e:
                    if is_page_disconnected_error(e):
                        raise
                    break

                for src in state.get('imgs', []):
                    src = src.strip()
                    if src.startswith('//'):
                        src = 'https:' + src
                    if src.startswith('http') and src not in images:
                        if not any(bad in src.lower() for bad in BAD_IMAGE_KEYWORDS):
                            images.append(src)
                            if on_new_image:
                                on_new_image(len(images), src)

                moved = abs(state.get('newY', 0) - state.get('prevY', 0)) > 2
                grew = state.get('newHeight', 0) > state.get('prevHeight', 0)
                if moved or grew:
                    same_bottom = 0
                    time.sleep(0.15)
                else:
                    same_bottom += 1
                    if same_bottom >= 4:
                        break
                    time.sleep(0.15)

            if images:
                log(tr("log_madara_bottom_reached", count=len(images)), "info")
            return images
        finally:
            _set_madara_load_mode(page, False)

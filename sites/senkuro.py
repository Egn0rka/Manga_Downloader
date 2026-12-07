import re
import time
import random
import threading
from urllib.parse import urlparse
import requests

from i18n import tr
from utils import make_chapter_entry
from browser import bypass_age_warning, is_page_disconnected_error
from sites.base import BaseSiteProvider

SENKURO_DOMAINS = [
    "senkuro.com",
    "senkognito.com"
]

BAD_IMAGE_KEYWORDS = [
    'avatar', 'cover', 'thumb', 'logo', 'icon',
    'banner', 'ads.', 'data:image'
]

ATOMIC_SCAN_SENKURO_JS = r"""
const targetChapterId = String(arguments[0]);
const doScroll = Boolean(arguments[1]);

const prevY = window.scrollY;
const prevHeight = document.body ? document.body.scrollHeight : 0;
const currentPath = window.location.pathname || '';

const pathChapterMatch = currentPath.match(/\/chapters\/(\d+)/);
const currentChapterId = pathChapterMatch ? pathChapterMatch[1] : targetChapterId;
const urlSwitchedToNext = Boolean(targetChapterId && currentChapterId !== targetChapterId);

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

function pickBestSrc(img) {
    const srcset = img.getAttribute('srcset') || img.getAttribute('data-srcset') || '';
    if (srcset) {
        const candidates = srcset.split(',')
            .map(s => s.trim().split(/\s+/)[0])
            .filter(Boolean);
        if (candidates.length > 0) {
            return resolveUrl(candidates[candidates.length - 1]);
        }
    }
    const raw = img.getAttribute('data-src')
        || img.getAttribute('data-original')
        || img.getAttribute('data-lazy-src')
        || img.getAttribute('src')
        || '';
    return resolveUrl(raw);
}

let boundaryEl = null;
const allAnchors = Array.from(document.querySelectorAll('a[href*="/chapters/"]'));
for (const a of allAnchors) {
    const href = a.getAttribute('href') || '';
    const m = href.match(/\/chapters\/(\d+)/);
    if (m && m[1] !== targetChapterId) {
        boundaryEl = a;
        break;
    }
}

if (!boundaryEl) {
    const walker = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_ELEMENT);
    let node;
    while ((node = walker.nextNode())) {
        if (node.children.length > 3) continue;
        const txt = (node.innerText || '').trim().toLowerCase();
        if (txt === 'над главой работали' || txt === 'к тайтлу' || txt.startsWith('следующая')) {
            boundaryEl = node;
            break;
        }
    }
}

const allImgs = Array.from(document.querySelectorAll('img'));
const validUrls = [];

for (const img of allImgs) {
    if (img.closest('header, nav, aside, footer, [role="dialog"]')) continue;
    if (boundaryEl) {
        const pos = boundaryEl.compareDocumentPosition(img);
        if (!(pos & Node.DOCUMENT_POSITION_PRECEDING)) {
            continue;
        }
    }
    if (img.complete && img.naturalWidth > 0 && img.naturalWidth < 250) continue;
    const url = pickBestSrc(img);
    if (url) {
        validUrls.push(url);
    }
}

let totalPages = 0;
if (!urlSwitchedToNext && document.body) {
    const sideNodes = Array.from(document.querySelectorAll('div, span, p, button'));
    for (const el of sideNodes) {
        if (el.children.length > 2) continue;
        const t = (el.innerText || '').trim();
        const m = t.match(/^(\d+)\s*\/\s*(\d+)$/);
        if (m) {
            const cur = parseInt(m[1], 10);
            const tot = parseInt(m[2], 10);
            if (cur >= 1 && cur <= tot && tot >= 1 && tot <= 500) {
                totalPages = tot;
                break;
            }
        }
    }
}

let reachedBoundary = false;
if (boundaryEl) {
    const rect = boundaryEl.getBoundingClientRect();
    if (rect.top <= window.innerHeight + 120) {
        reachedBoundary = true;
    }
}

if (doScroll && !urlSwitchedToNext && !reachedBoundary) {
    const step = Math.max(Math.round(window.innerHeight * 0.85), 750);
    window.scrollBy(0, step);
}

return {
    imgs: validUrls,
    totalPages: totalPages,
    urlSwitchedToNext: urlSwitchedToNext,
    reachedBoundary: reachedBoundary,
    prevY: prevY,
    newY: window.scrollY,
    prevHeight: prevHeight,
    newHeight: document.body ? document.body.scrollHeight : 0
};
"""


def _normalize_senkuro_title_url(url: str) -> str:
    parsed = urlparse(url)
    path = parsed.path.rstrip('/')
    if re.search(r'/manga/[^/]+$', path):
        path = path + '/chapters'
    return parsed._replace(path=path, query='', fragment='').geturl()


def _normalize_senkuro_chapter_url(url: str) -> str:
    parsed = urlparse(url)
    path = parsed.path.rstrip('/')
    match = re.search(r'^(/manga/[^/]+/chapters/\d+)', path)
    if match:
        path = match.group(1) + '/pages/1'
    return parsed._replace(path=path, query='', fragment='').geturl()


def _try_extract_senkuro_api(page, target_chapter_id: str) -> list[str]:
    if not target_chapter_id:
        return []
    try:
        raw_urls = page.run_js(r"""
            const targetId = String(arguments[0]);
            const visited = new WeakSet();
            let foundPages = null;

            function searchObj(obj, depth) {
                if (!obj || typeof obj !== 'object' || depth > 12 || foundPages) return;
                if (visited.has(obj)) return;
                visited.add(obj);

                if (String(obj.id || '') === targetId && Array.isArray(obj.pages) && obj.pages.length > 0) {
                    foundPages = obj.pages;
                    return;
                }

                if (Array.isArray(obj)) {
                    for (let i = 0; i < obj.length; i++) {
                        searchObj(obj[i], depth + 1);
                        if (foundPages) return;
                    }
                } else {
                    for (const key of Object.keys(obj)) {
                        searchObj(obj[key], depth + 1);
                        if (foundPages) return;
                    }
                }
            }

            try {
                if (window.__NUXT__) searchObj(window.__NUXT__, 0);
            } catch (e) {}

            try {
                if (!foundPages && window.useNuxtApp) {
                    const nuxt = window.useNuxtApp();
                    if (nuxt && nuxt.payload) searchObj(nuxt.payload, 0);
                }
            } catch (e) {}

            if (!foundPages) return [];

            const sorted = foundPages.slice().sort((a, b) => {
                const na = Number(a && (a.number ?? a.index ?? 0));
                const nb = Number(b && (b.number ?? b.index ?? 0));
                return na - nb;
            });

            return sorted.map(p => {
                if (!p) return '';
                if (typeof p === 'string') return p;
                if (p.image) {
                    if (typeof p.image === 'string') return p.image;
                    if (p.image.original && p.image.original.url) return p.image.original.url;
                    if (p.image.url) return p.image.url;
                }
                return p.url || p.src || '';
            }).filter(Boolean);
        """, target_chapter_id) or []
    except Exception as e:
        if is_page_disconnected_error(e):
            raise
        raw_urls = []

    images = []
    for src in raw_urls:
        src = src.strip()
        if src.startswith('//'):
            src = 'https:' + src
        if src.startswith('http') and src not in images:
            images.append(src)
    return images


def _detect_senkuro_chapter_slug(page, fallback_id: str) -> str:
    try:
        header_txt = page.run_js(r"""
            const els = Array.from(document.querySelectorAll('header *, nav *, a, span, h1, h2, div'));
            for (const el of els) {
                if (el.children.length > 2) continue;
                const t = (el.innerText || '').trim();
                if (/(?:том|vol\.?)\s*\d+.*(?:глава|ch\.?)\s*\d+/i.test(t) && t.length < 60) {
                    return t;
                }
            }
            return document.title || '';
        """) or ""
        vol_m = re.search(r'(?:том|vol\.?|volume)\s*(\d+(?:\.\d+)?)', header_txt, re.IGNORECASE)
        ch_m = re.search(r'(?:глава|ch\.?|chapter)\s*(\d+(?:\.\d+)?)', header_txt, re.IGNORECASE)
        if ch_m:
            vol = vol_m.group(1) if vol_m else "1"
            num = ch_m.group(1)
            return f"v{vol}-c{num}"
    except Exception as e:
        if is_page_disconnected_error(e):
            raise
    return f"ch-{fallback_id}"

_SENKURO_VERTICAL_LS: dict[str, str] = {}


def _is_senkuro_vertical_cached(page) -> bool:
    if not _SENKURO_VERTICAL_LS:
        return False
    try:
        return bool(page.run_js(r"""
            const expected = arguments[0] || {};
            const keys = Object.keys(expected);
            if (keys.length === 0) return false;
            return keys.every(k => window.localStorage.getItem(k) === expected[k]);
        """, _SENKURO_VERTICAL_LS))
    except Exception as e:
        if is_page_disconnected_error(e):
            raise
        return False


def ensure_senkuro_vertical_mode(
    page,
    on_log=None,
    stop_event: threading.Event | None = None
) -> bool:
    """Відкриває налаштування читалки Senkuro та перемикає режим читання на вертикальний."""
    if _is_senkuro_vertical_cached(page):
        return True

    try:
        # 1. Чекаємо монтування інтерфейсу читалки (кнопки налаштувань)
        gear_ready = False
        for _ in range(25):
            if stop_event and stop_event.is_set():
                return False
            gear_ready = bool(page.run_js(r"""
                const btn = document.querySelector('button[aria-label="setting"], .nav-panel__bar button[aria-label*="set" i]');
                if (!btn) return false;
                const r = btn.getBoundingClientRect();
                return r.width > 0 && r.height > 0;
            """))
            if gear_ready:
                break
            time.sleep(0.2)

        if not gear_ready:
            return False

        # Якщо вже завантажено кілька вертикально розташованих сторінок — режим уже вертикальний
        already_stacked = bool(page.run_js(r"""
            const imgs = Array.from(document.querySelectorAll('.reader-inner img, main img'))
                .filter(img => {
                    const r = img.getBoundingClientRect();
                    return r.width >= 250 && r.height >= 250;
                });
            if (imgs.length < 2) return false;
            return Math.abs(imgs[1].getBoundingClientRect().top - imgs[0].getBoundingClientRect().top) > 150;
        """))
        if already_stacked:
            return True

        before_ls = page.run_js(r"""
            const snap = {};
            for (let i = 0; i < window.localStorage.length; i++) {
                const k = window.localStorage.key(i);
                snap[k] = window.localStorage.getItem(k);
            }
            return snap;
        """) or {}

        # 2. Відкриваємо панель «Настройки читалки»
        gear_el = page.ele('css:button[aria-label="setting"]', timeout=0.8)
        if gear_el:
            try:
                gear_el.click(by_js=False)
            except Exception:
                gear_el.click(by_js=True)
        else:
            page.run_js('const b = document.querySelector(\'button[aria-label="setting"]\'); if (b) b.click();')

        # 3. Чекаємо відкриття правої панелі (reader-sedebar--open)
        drawer_open = False
        for _ in range(15):
            if stop_event and stop_event.is_set():
                return False
            time.sleep(0.1)
            drawer_open = bool(page.run_js(r"""
                const drawer = document.querySelector('.reader-sedebar--open');
                if (drawer) return true;
                return Array.from(document.querySelectorAll('.reader-sedebar__caption, header, div, span')).some(el => {
                    const t = (el.innerText || '').trim().toLowerCase();
                    return t === 'режим чтения' || t === 'режим читання' || t === 'reading mode';
                });
            """))
            if drawer_open:
                break

        if not drawer_open:
            return False

        # 4. Знаходимо ліву кнопку в блоці «Режим чтения» (вертикальний режим)
        tagged = bool(page.run_js(r"""
            document.querySelectorAll('[data-dl-senkuro-vert]').forEach(el => el.removeAttribute('data-dl-senkuro-vert'));

            const scope = document.querySelector('.reader-sedebar--open') || document;
            const captions = Array.from(scope.querySelectorAll('.reader-sedebar__caption, header, div, span, p'));
            const modeCaption = captions.find(el => {
                if (el.children.length > 1) return false;
                const t = (el.innerText || '').trim().toLowerCase();
                return t === 'режим чтения' || t === 'режим читання' || t === 'reading mode';
            });

            let labels = [];
            if (modeCaption && modeCaption.parentElement) {
                labels = Array.from(modeCaption.parentElement.querySelectorAll('.radio-button__label, [role="radio"], label'));
            }
            if (labels.length < 2) {
                labels = Array.from(scope.querySelectorAll('.radio-button__label'));
            }

            const visibleLabels = labels.filter(el => {
                const r = el.getBoundingClientRect();
                return r.width > 40 && r.height > 20;
            });
            if (visibleLabels.length < 2) return false;

            visibleLabels.sort((a, b) => a.getBoundingClientRect().left - b.getBoundingClientRect().left);
            const target = visibleLabels[0].closest('label, [role="radio"]') || visibleLabels[0];
            target.setAttribute('data-dl-senkuro-vert', '1');
            return true;
        """))

        if not tagged:
            return False

        vert_el = page.ele('css:[data-dl-senkuro-vert="1"]', timeout=0.8)
        if vert_el:
            try:
                vert_el.click(by_js=False)
            except Exception:
                vert_el.click(by_js=True)
        else:
            page.run_js('const v = document.querySelector(\'[data-dl-senkuro-vert="1"]\'); if (v) v.click();')

        time.sleep(0.35)

        # 5. Вимикаємо перемикач «Все главы подряд», якщо він увімкнувся після переходу у вертикальний режим
        page.run_js(r"""
            const scope = document.querySelector('.reader-sedebar--open') || document;
            const nodes = Array.from(scope.querySelectorAll('div, span, label, p'));
            for (const el of nodes) {
                if (el.children.length > 2) continue;
                const t = (el.innerText || '').trim().toLowerCase();
                if (t === 'все главы подряд' || t === 'всі глави поспіль' || t === 'all chapters in a row') {
                    const row = el.closest('label') || el.parentElement;
                    if (row) {
                        const cb = row.querySelector('input[type="checkbox"]');
                        if (cb && cb.checked) {
                            cb.click();
                        }
                    }
                    break;
                }
            }
        """)

        time.sleep(0.25)

        # Запам'ятовуємо змінені ключі localStorage для наступних глав
        after_ls = page.run_js(r"""
            const snap = {};
            for (let i = 0; i < window.localStorage.length; i++) {
                const k = window.localStorage.key(i);
                snap[k] = window.localStorage.getItem(k);
            }
            return snap;
        """) or {}
        for k, v in after_ls.items():
            if before_ls.get(k) != v and v is not None:
                _SENKURO_VERTICAL_LS[k] = v

        # 6. Закриваємо панель налаштувань (кнопка '>' у шапці або backdrop)
        page.run_js(r"""
            const headerBtns = Array.from(document.querySelectorAll('.reader-sedebar--open .reader-sedebar__header button'))
                .filter(b => b.getBoundingClientRect().width > 0);
            if (headerBtns.length > 0) {
                headerBtns.sort((a, b) => b.getBoundingClientRect().right - a.getBoundingClientRect().right);
                headerBtns[0].click();
            }
            const backdrop = document.querySelector('.backdrop');
            if (backdrop) backdrop.click();
            document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
        """)

        time.sleep(0.35)
        if on_log:
            on_log("Режим читання Senkuro перемкнено на вертикальний.", "info")
        return True
    except Exception as e:
        if is_page_disconnected_error(e):
            raise
        return False

class SenkuroProvider(BaseSiteProvider):
    name = "senkuro"
    uses_browser = True
    download_workers = 5

    def matches(self, url: str) -> bool:
        netloc = urlparse(url).netloc.lower()
        return any(netloc == d or netloc.endswith("." + d) for d in SENKURO_DOMAINS)

    def is_chapter_url(self, url: str) -> bool:
        return bool(re.search(r'/chapters/\d+', urlparse(url).path.lower()))

    def parse_slugs(self, url: str) -> tuple[str, str]:
        parts = [p for p in urlparse(url).path.strip('/').split('/') if p]
        manga_slug = parts[1] if len(parts) > 1 and parts[0].lower() == 'manga' else (parts[0] if parts else "manga")
        ch_id = parts[3] if len(parts) > 3 and parts[2].lower() == 'chapters' else "chapter"
        return manga_slug, f"id-{ch_id}"

    def on_first_image_loaded(self, page, ch_url: str, current_chapter_slug: str) -> str:
        if current_chapter_slug.startswith("id-"):
            fallback_id = current_chapter_slug[3:]
            return _detect_senkuro_chapter_slug(page, fallback_id)
        return current_chapter_slug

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

        target_url = _normalize_senkuro_title_url(url)
        log(tr("log_goto_title", url=target_url), "info")
        try:
            page.get(target_url)
        except Exception as e:
            if is_page_disconnected_error(e):
                raise
            log(tr("log_page_load_err", err=e), "error")
            return []

        if stop_event and stop_event.is_set():
            return []

        bypass_age_warning(page)
        time.sleep(1.2)
        log(tr("log_getting_chapters"), "info")

        parsed_base = urlparse(target_url)
        base_origin = f"{parsed_base.scheme}://{parsed_base.netloc}"

        try:
            page.scroll.to_top()
        except Exception as e:
            if is_page_disconnected_error(e):
                raise
        time.sleep(0.4)

        seen_chapters: dict[str, dict] = {}
        same_pos_count = 0

        for _ in range(180):
            if stop_event and stop_event.is_set():
                log(tr("log_scan_stopped"), "warn")
                break

            try:
                step_data = page.run_js(r"""
                    const prevY = window.scrollY;
                    const prevH = document.body ? document.body.scrollHeight : 0;

                    const items = [];
                    const links = Array.from(document.querySelectorAll('a[href*="/chapters/"]'));
                    for (const a of links) {
                        const rawHref = a.getAttribute('href') || a.href || '';
                        const m = rawHref.match(/\/manga\/([^\/]+)\/chapters\/(\d+)/);
                        if (!m) continue;

                        const fullText = (a.innerText || a.textContent || '').trim();
                        const lines = fullText.split(/\r?\n/).map(l => l.trim()).filter(Boolean);

                        let vol = '1';
                        let num = '';

                        for (const line of lines) {
                            if (/^\d{4}-\d{2}-\d{2}$/.test(line) || /^\d{1,2}\.\d{1,2}\.\d{2,4}$/.test(line)) {
                                continue;
                            }

                            const volMatch = line.match(/(?:том|vol\.?|volume)\s*(\d+(?:\.\d+)?)/i);
                            if (volMatch) vol = volMatch[1];

                            const chMatch = line.match(/(?:глава|ch\.?|chapter)\s*(\d+(?:\.\d+)?)/i);
                            if (chMatch) {
                                num = chMatch[1];
                            } else if (!num && /^\d+(?:\.\d+)?$/.test(line)) {
                                num = line;
                            }
                        }

                        if (!num) {
                            const titleAttr = a.getAttribute('title') || '';
                            const tMatch = titleAttr.match(/(?:глава|ch\.?|chapter)\s*(\d+(?:\.\d+)?)/i);
                            if (tMatch) num = tMatch[1];
                            const vMatch = titleAttr.match(/(?:том|vol\.?|volume)\s*(\d+(?:\.\d+)?)/i);
                            if (vMatch) vol = vMatch[1];
                        }

                        items.push({
                            slug: m[1],
                            chapterId: m[2],
                            vol: vol,
                            num: num || '0'
                        });
                    }

                    window.scrollBy(0, Math.max(Math.round(window.innerHeight * 1.6), 1200));

                    return {
                        items: items,
                        moved: Math.abs(window.scrollY - prevY) > 2 || (document.body ? document.body.scrollHeight : 0) !== prevH
                    };
                """) or {}

                for item in step_data.get('items', []):
                    ch_id = item.get('chapterId', '')
                    slug = item.get('slug', '')
                    if not ch_id or not slug:
                        continue

                    ch_url = f"{base_origin}/manga/{slug}/chapters/{ch_id}/pages/1"
                    if ch_url not in seen_chapters:
                        seen_chapters[ch_url] = make_chapter_entry(
                            vol=item.get('vol', '1'),
                            ch_num=item.get('num', '0'),
                            url=ch_url,
                            bid="",
                            team=""
                        )

                if step_data.get('moved'):
                    same_pos_count = 0
                    time.sleep(random.uniform(0.18, 0.28))
                else:
                    same_pos_count += 1
                    if same_pos_count >= 6:
                        break
                    time.sleep(0.25)
            except Exception as e:
                if is_page_disconnected_error(e):
                    raise
                break

        chapters_list = list(seen_chapters.values())
        chapters_list.sort(key=lambda x: (x['vol_float'], x['num_float']))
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

        target_url = _normalize_senkuro_chapter_url(url)
        id_match = re.search(r'/chapters/(\d+)', urlparse(target_url).path)
        target_chapter_id = id_match.group(1) if id_match else ""

        log(tr("log_goto_chapter", url=target_url), "info")
        try:
            page.get(target_url)
        except Exception as e:
            if is_page_disconnected_error(e):
                raise
            log(tr("log_reader_open_err", err=e), "error")
            return []

        if stop_event and stop_event.is_set():
            return []

        bypass_age_warning(page)
        ensure_senkuro_vertical_mode(page, on_log=on_log, stop_event=stop_event)
        log(tr("log_getting_pages"), "info")

        # Спосіб 1: Через Nuxt 3 payload/state
        for _ in range(12):
            if stop_event and stop_event.is_set():
                return []
            time.sleep(0.2)
            api_imgs = _try_extract_senkuro_api(page, target_chapter_id)
            if len(api_imgs) > 0:
                log(tr("log_senkuro_api_found", count=len(api_imgs)), "success")
                if on_total_pages:
                    on_total_pages(len(api_imgs))
                if on_new_image:
                    for idx, img_url in enumerate(api_imgs, 1):
                        on_new_image(idx, img_url)
                return api_imgs

        # Спосіб 2: Контрольований скрол до межі глави
        log(tr("log_turbo_scan"), "warn")
        try:
            page.scroll.to_top()
        except Exception as e:
            if is_page_disconnected_error(e):
                raise

        images: list[str] = []
        total_pages = 0
        same_bottom_count = 0
        boundary_retries = 0

        def collect_filtered(raw_list: list[str]):
            for src in raw_list:
                if src.startswith('//'):
                    src = 'https:' + src
                if src.startswith('http') and src not in images:
                    src_lower = src.lower()
                    if not any(bad in src_lower for bad in BAD_IMAGE_KEYWORDS):
                        images.append(src)
                        if on_new_image:
                            on_new_image(len(images), src)

        for _ in range(500):
            if stop_event and stop_event.is_set():
                log(tr("log_chapter_scan_aborted"), "warn")
                break

            prev_len = len(images)
            try:
                state = page.run_js(ATOMIC_SCAN_SENKURO_JS, target_chapter_id, True) or {}
            except Exception as e:
                if is_page_disconnected_error(e):
                    raise
                break

            if total_pages == 0 and state.get('totalPages', 0) > 0:
                total_pages = state['totalPages']
                log(tr("log_total_pages", total=total_pages), "info")
                if on_total_pages:
                    on_total_pages(total_pages)

            collect_filtered(state.get('imgs', []))

            if total_pages > 0 and len(images) >= total_pages:
                log(tr("log_collected_all_pages", count=len(images)), "success")
                break

            url_switched = state.get('urlSwitchedToNext', False)
            reached_boundary = state.get('reachedBoundary', False)

            if url_switched or reached_boundary:
                if total_pages > 0 and len(images) < total_pages and boundary_retries < 12:
                    boundary_retries += 1
                    if boundary_retries % 3 == 1:
                        log(tr("log_waiting_pages", cur=len(images), total=total_pages), "warn")
                    try:
                        page.run_js('window.scrollBy(0, -500);')
                    except Exception as e:
                        if is_page_disconnected_error(e):
                            raise
                    time.sleep(0.3)
                    continue

                log(tr("log_senkuro_boundary", count=len(images)), "info")
                break

            moved = abs(state.get('newY', 0) - state.get('prevY', 0)) > 2
            grew = state.get('newHeight', 0) > state.get('prevHeight', 0)
            got_new = len(images) > prev_len

            if moved or grew or got_new:
                same_bottom_count = 0
                time.sleep(random.uniform(0.18, 0.28))
            else:
                same_bottom_count += 1
                if same_bottom_count >= 10:
                    break
                time.sleep(0.25)

        return images

import time
import random
import threading
from urllib.parse import urlparse, parse_qs, urlencode
import requests

from i18n import tr
from utils import make_chapter_entry
from browser import bypass_age_warning, is_page_disconnected_error
from sites.base import BaseSiteProvider

LIB_SOCIAL_KEYWORDS = [
    "mangalib",
    "hentailib",
    "slashlib",
    "shlib",
    "yaoilib",
    "ranobelib",
    "animelib",
    "lib.social"
]

AGE_RESTRICTED_KEYWORDS = ["hentai", "slash", "shlib", "yaoi"]

ATOMIC_SCAN_AND_SCROLL_JS = r"""
const doScroll = arguments[0];
const scrollMultiplier = arguments[1];

const prevHeight = document.body ? document.body.scrollHeight : 0;
const prevY = window.scrollY;

const imgs = Array.from(document.querySelectorAll('img')).map(img =>
    img.getAttribute('data-src') || img.getAttribute('src') || img.getAttribute('data-srcset') || ''
).filter(Boolean);

let totalPages = 0;
if (document.body) {
    const visibleText = document.body.innerText || '';
    const clone = document.body.cloneNode(true);
    clone.querySelectorAll('script, style, noscript').forEach(el => el.remove());
    const fullText = clone.textContent || '';
    for (const txt of [visibleText, fullText]) {
        const regex = /\b(\d+)\s*(?:\/|з|из)\s*(\d+)\b/g;
        let m;
        while ((m = regex.exec(txt)) !== null) {
            const cur = parseInt(m[1], 10);
            const tot = parseInt(m[2], 10);
            if (cur >= 1 && cur <= tot && tot >= 2 && tot <= 500) {
                if (tot > totalPages) totalPages = tot;
            }
        }
        if (totalPages > 0) break;
    }
}

const bodyLower = (document.body ? document.body.innerText : '').toLowerCase();
const hasEndMarker = ["комментари", "наступна глава", "next chapter", "следующая глава"]
    .some(w => bodyLower.includes(w));

if (doScroll) {
    const step = Math.max(Math.round(window.innerHeight * scrollMultiplier), 1500);
    window.scrollBy(0, step);
}

const newHeight = document.body ? document.body.scrollHeight : 0;
const newY = window.scrollY;

return {
    imgs: imgs,
    totalPages: totalPages,
    hasEndMarker: hasEndMarker,
    prevHeight: prevHeight,
    newHeight: newHeight,
    prevY: prevY,
    newY: newY
};
"""


def _try_extract_images_from_api(page) -> list[str]:
    """Спроба отримати прямий список сторінок із JS-даних сторінки (Nuxt 3 / __DATA__ / __pg)."""
    images = []
    try:
        js_cmd = r"""
        let imgs = [];
        let srv = "";

        if (window.__pg && window.__pg.length > 0) {
            imgs = window.__pg;
        } else if (window.__info && window.__info.pages && window.__info.pages.length > 0) {
            imgs = window.__info.pages;
        } else if (window.__DATA__) {
            if (window.__DATA__.pages && Array.isArray(window.__DATA__.pages)) imgs = window.__DATA__.pages;
            else if (window.__DATA__.pages && window.__DATA__.pages.list) imgs = window.__DATA__.pages.list;
            else if (window.__DATA__.reader && window.__DATA__.reader.pages) {
                if (Array.isArray(window.__DATA__.reader.pages)) imgs = window.__DATA__.reader.pages;
                else if (window.__DATA__.reader.pages.list) imgs = window.__DATA__.reader.pages.list;
            }
        }

        if (imgs.length === 0 && window.useNuxtApp) {
            try {
                let payload = window.useNuxtApp().payload;
                if (payload && payload.data) {
                    for (let key in payload.data) {
                        let data = payload.data[key];
                        if (data && data.pages) {
                            if (Array.isArray(data.pages)) imgs = data.pages;
                            else if (data.pages.list) imgs = data.pages.list;
                        } else if (data && data.chapter && data.chapter.pages) {
                            imgs = data.chapter.pages;
                        }
                    }
                }
            } catch(e) {}
        }

        try {
            srv = (window.__info && window.__info.servers && window.__info.servers.main) || 
                  (window.__DATA__ && window.__DATA__.servers && window.__DATA__.servers.main) || "";
            if (!srv && window.useNuxtApp) {
                 let payload = window.useNuxtApp().payload;
                 for (let key in payload.state) {
                      if (payload.state[key] && payload.state[key].servers && payload.state[key].servers.main) {
                           srv = payload.state[key].servers.main;
                      }
                 }
            }
        } catch(e) {}

        return { images: imgs, server: srv };
        """
        api_result = page.run_js(js_cmd)

        if api_result and isinstance(api_result, dict):
            pg_data = api_result.get('images', [])
            server = api_result.get('server', "")

            if pg_data and isinstance(pg_data, list) and len(pg_data) > 0:
                for item in pg_data:
                    img_path = item.get('u') or item.get('url') if isinstance(item, dict) else item
                    if img_path:
                        if not img_path.startswith('http') and not img_path.startswith('//'):
                            full_url = server.rstrip('/') + '/' + img_path.lstrip('/')
                        elif img_path.startswith('//'):
                            full_url = 'https:' + img_path
                        else:
                            full_url = img_path
                        if full_url not in images:
                            images.append(full_url)
    except Exception as e:
        if is_page_disconnected_error(e):
            raise
    return images


def _append_valid_images(raw_srcs, images, on_new_image=None):
    for src in raw_srcs:
        if src.startswith('//'):
            src = 'https:' + src
        if src.startswith('http') and src not in images:
            src_lower = src.lower()
            if any(k in src_lower for k in ['/chapters/', '/manga/', '/hentai/', '/pages/', 'lib.social']):
                if not any(bad in src_lower for bad in ['avatar', 'cover', 'thumb', 'logo', 'icon']):
                    images.append(src)
                    if on_new_image:
                        on_new_image(len(images), src)

def _get_reader_mode(page) -> str:
    """Повертає поточний режим читання з DOM ('horizontal', 'vertical', 'strip' або '')."""
    try:
        return str(page.run_js(r"""
            const el = document.querySelector('[data-reader-mode]');
            return el ? (el.getAttribute('data-reader-mode') || '').toLowerCase() : '';
        """) or "")
    except Exception as e:
        if is_page_disconnected_error(e):
            raise
        return ""


def ensure_vertical_reading_mode(
    page,
    on_log=None,
    stop_event: threading.Event | None = None
) -> bool:
    """Чекає рендеру читалки .lib та примусово перемикає data-reader-mode на vertical."""
    try:
        # 1. Чекаємо монтування читалки та перевіряємо поточний data-reader-mode
        for _ in range(30):
            if stop_event and stop_event.is_set():
                return False
            mode = _get_reader_mode(page)
            if mode in ("vertical", "strip"):
                return True
            if mode == "horizontal":
                break
            time.sleep(0.2)

        if _get_reader_mode(page) in ("vertical", "strip"):
            return True

        # 2. Знаходимо саме компактний контейнер шестерні (48x48) справа всередині <header>
        find_gear_js = r"""
            document.querySelectorAll('[data-dl-gear-btn]').forEach(el => el.removeAttribute('data-dl-gear-btn'));
            window.scrollTo(0, 0);

            const isDrawerOpen = () => {
                return Array.from(document.querySelectorAll('div, span, p, h2, h3, label')).some(el => {
                    if (el.children.length > 1) return false;
                    const t = (el.innerText || '').trim().toLowerCase();
                    return t === 'режим чтения' || t === 'режим читання' || t === 'reading mode';
                });
            };
            if (isDrawerOpen()) return 'already_open';

            const header = document.querySelector('header');
            const scope = header || document;
            const svgs = Array.from(scope.querySelectorAll('svg'));
            const candidates = [];

            for (const svg of svgs) {
                if (svg.closest('a')) continue;
                const rect = svg.getBoundingClientRect();
                if (rect.width < 12 || rect.width > 48 || rect.height < 12 || rect.height > 48) continue;
                if (rect.top < 0 || rect.top > 85) continue;
                if (rect.right < window.innerWidth - 180 || rect.right > window.innerWidth) continue;

                let btn = svg.parentElement;
                while (btn && btn !== header && btn !== document.body) {
                    const bRect = btn.getBoundingClientRect();
                    if (bRect.width >= 24 && bRect.width <= 80 && bRect.height >= 24 && bRect.height <= 80) {
                        break;
                    }
                    btn = btn.parentElement;
                }

                if (!btn || btn === header || btn === document.body || btn.id === 'app' || btn.closest('a')) {
                    continue;
                }

                const style = window.getComputedStyle(btn);
                if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') continue;

                candidates.push({ btn, right: rect.right });
            }

            if (candidates.length === 0) return 'not_found';

            candidates.sort((a, b) => b.right - a.right);
            candidates[0].btn.setAttribute('data-dl-gear-btn', '1');
            return 'tagged';
        """

        gear_found = page.run_js(find_gear_js)
        if gear_found == 'not_found':
            return False

        # 3. Клікаємо по шестерні налаштувань
        if gear_found == 'tagged':
            gear_el = page.ele('css:[data-dl-gear-btn="1"]', timeout=0.8)
            if gear_el:
                try:
                    gear_el.click(by_js=False)
                except Exception:
                    gear_el.click(by_js=True)
            else:
                page.run_js('const b = document.querySelector(\'[data-dl-gear-btn="1"]\'); if (b) b.click();')

        # 4. Чекаємо відкриття правої панелі «Настройки» -> «Режим чтения»
        drawer_ready = False
        for _ in range(15):
            if stop_event and stop_event.is_set():
                return False
            time.sleep(0.1)
            drawer_ready = bool(page.run_js(r"""
                return Array.from(document.querySelectorAll('div, span, p, h2, h3, label')).some(el => {
                    if (el.children.length > 1) return false;
                    const t = (el.innerText || '').trim().toLowerCase();
                    return t === 'режим чтения' || t === 'режим читання' || t === 'reading mode';
                });
            """))
            if drawer_ready:
                break

        if not drawer_ready:
            return False

        # 5. Знаходимо і клікаємо кнопку «Вертикальный» (або «Полоса»)
        opt_tagged = page.run_js(r"""
            document.querySelectorAll('[data-dl-vertical-btn]').forEach(el => el.removeAttribute('data-dl-vertical-btn'));

            const primary = ['вертикальный', 'вертикальний', 'vertical'];
            const secondary = ['полоса', 'стрічка', 'strip'];

            const findOption = (names) => {
                const nodes = Array.from(document.querySelectorAll('button, label, [role="radio"], [role="tab"], [role="button"], div, span'));
                for (const el of nodes) {
                    if (el.children.length > 1 || el.closest('a')) continue;
                    const txt = (el.innerText || '').trim().toLowerCase();
                    if (names.includes(txt)) {
                        const target = el.closest('button, label, [role="radio"], [role="tab"], [role="button"]') || el;
                        const r = target.getBoundingClientRect();
                        if (r.width > 0 && r.width <= 300 && r.height > 0 && r.height <= 80) {
                            return target;
                        }
                    }
                }
                return null;
            };

            const target = findOption(primary) || findOption(secondary);
            if (!target) return false;
            target.setAttribute('data-dl-vertical-btn', '1');
            return true;
        """)

        if not opt_tagged:
            return False

        opt_el = page.ele('css:[data-dl-vertical-btn="1"]', timeout=0.8)
        if opt_el:
            try:
                opt_el.click(by_js=False)
            except Exception:
                opt_el.click(by_js=True)
        else:
            page.run_js('const o = document.querySelector(\'[data-dl-vertical-btn="1"]\'); if (o) o.click();')

        time.sleep(0.35)

        # 6. Закриваємо панель налаштувань (хрестик біля заголовка або Escape)
        page.run_js(r"""
            const headers = Array.from(document.querySelectorAll('div, span, p, h2, h3'));
            for (const h of headers) {
                if (h.children.length > 1) continue;
                const t = (h.innerText || '').trim().toLowerCase();
                if (t === 'настройки' || t === 'налаштування' || t === 'settings') {
                    const row = h.parentElement;
                    if (row) {
                        const closeBtn = Array.from(row.querySelectorAll('button, [role="button"], svg'))
                            .find(el => !el.closest('a') && el.getBoundingClientRect().width <= 60);
                        if (closeBtn) {
                            (closeBtn.closest('button, [role="button"]') || closeBtn).click();
                            break;
                        }
                    }
                }
            }
            document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
        """)

        time.sleep(0.35)
        switched = _get_reader_mode(page) in ("vertical", "strip")
        if switched and on_log:
            on_log("Режим читання перемкнено на вертикальний.", "info")
        return switched
    except Exception as e:
        if is_page_disconnected_error(e):
            raise
        return False

class LibSocialProvider(BaseSiteProvider):
    name = "lib_social"
    uses_browser = True
    download_workers = 5

    def matches(self, url: str) -> bool:
        netloc = urlparse(url).netloc.lower()
        return any(kw in netloc for kw in LIB_SOCIAL_KEYWORDS)

    def is_chapter_url(self, url: str) -> bool:
        return "/read/" in url

    def requires_age_verification(self, url: str) -> bool:
        domain = urlparse(url).netloc.lower()
        return any(k in domain for k in AGE_RESTRICTED_KEYWORDS)

    def parse_slugs(self, url: str) -> tuple[str, str]:
        parts = [p for p in urlparse(url).path.strip('/').split('/') if p]
        if parts and parts[0] == 'ru':
            parts = parts[1:]
        manga_slug = parts[0] if len(parts) > 0 else "manga"

        chapter_parts = []
        for p in parts:
            if p.startswith('v') or p.startswith('c') or p.isdigit() or p == 'read':
                if p != 'read':
                    chapter_parts.append(p)
        chapter_slug = "-".join(chapter_parts) if chapter_parts else "chapter"
        return manga_slug, chapter_slug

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

        bypass_age_warning(page)
        time.sleep(1.2)

        log(tr("log_getting_chapters"), "info")
        chapters_list = []

        # Спосіб 1: Внутрішній JS API
        try:
            js_cmd = r"""
            let list = null;
            let branches = null;
            if (window.__DATA__ && window.__DATA__.chapters) {
                list = window.__DATA__.chapters.list || null;
                branches = window.__DATA__.chapters.branches || null;
            } else if (window.__info && window.__info.chapters) {
                list = window.__info.chapters;
            }
            return list ? { list: list, branches: branches } : null;
            """
            api_payload = page.run_js(js_cmd)

            if api_payload and isinstance(api_payload.get('list'), list):
                chapters_data = api_payload['list']
                raw_branches = api_payload.get('branches')

                branch_map: dict[str, str] = {}
                if isinstance(raw_branches, list):
                    for b in raw_branches:
                        if isinstance(b, dict) and b.get('id') is not None:
                            teams = b.get('teams') or []
                            names = [t.get('name') for t in teams if isinstance(t, dict) and t.get('name')]
                            if names:
                                branch_map[str(b['id'])] = " & ".join(names)
                elif isinstance(raw_branches, dict):
                    for b_id, b in raw_branches.items():
                        if isinstance(b, dict):
                            teams = b.get('teams') or []
                            names = [t.get('name') for t in teams if isinstance(t, dict) and t.get('name')]
                            if names:
                                branch_map[str(b_id)] = " & ".join(names)

                orig_qs = parse_qs(urlparse(url).query)
                ui_val = orig_qs.get('ui', [None])[0]

                for ch in chapters_data:
                    vol = str(ch.get('volume', '1'))
                    ch_num = str(ch.get('number', '1'))
                    bid = str(ch['branch_id']) if ch.get('branch_id') is not None else ""

                    team_name = ""
                    if isinstance(ch.get('teams'), list):
                        t_names = [t.get('name') for t in ch['teams'] if isinstance(t, dict) and t.get('name')]
                        if t_names:
                            team_name = " & ".join(t_names)
                    if not team_name and bid in branch_map:
                        team_name = branch_map[bid]

                    base_url = f"{urlparse(url).scheme}://{urlparse(url).netloc}"
                    main_path = urlparse(url).path
                    for infix in ['/manga/', '/hentai/', '/yaoi/', '/slash/', '/ranobe/', '/anime/', '/comic/']:
                        main_path = main_path.replace(infix, '/')
                    main_path = main_path.rstrip('/')

                    ch_url = f"{base_url}{main_path}/read/v{vol}/c{ch_num}"

                    qs_dict = {}
                    if bid:
                        qs_dict['bid'] = bid
                    if ui_val:
                        qs_dict['ui'] = str(ui_val)

                    if qs_dict:
                        ch_url += "?" + urlencode(sorted(qs_dict.items()))

                    chapters_list.append(make_chapter_entry(vol, ch_num, ch_url, bid=bid, team=team_name))

                if len(chapters_list) > 0:
                    unique_chapters = {c['url']: c for c in chapters_list}.values()
                    chapters_list = list(unique_chapters)
                    chapters_list.sort(key=lambda x: (x['vol_float'], x['num_float']))
                    return chapters_list
        except Exception as e:
            if is_page_disconnected_error(e):
                raise

        # Спосіб 2: Швидке сканування HTML із атомарним JS-скролом
        log(tr("log_api_fallback_html"), "warn")
        seen_urls = set()
        chapters_list = []

        try:
            page.scroll.to_top()
        except Exception as e:
            if is_page_disconnected_error(e):
                raise
        time.sleep(0.5)

        same_pos_count = 0

        for _ in range(150):
            if stop_event and stop_event.is_set():
                log(tr("log_scan_stopped"), "warn")
                break

            try:
                step_data = page.run_js(r"""
                    const prevY = window.scrollY;
                    const prevH = document.body ? document.body.scrollHeight : 0;

                    const isNoiseLine = (line) => {
                        const s = line.trim();
                        if (!s) return true;
                        if (/^(том|volume|vol\.?)\s*\d+/i.test(s)) return true;
                        if (/^(глава|chapter|ch\.?)\s*[\d\.]+/i.test(s)) return true;
                        if (/^\d{1,2}\.\d{1,2}\.\d{2,4}$/.test(s)) return true;
                        if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return true;
                        if (/^\d+\s*(сек|мин|хв|час|год|дн|нед|тиж|мес|міс|рік|рок)/i.test(s)) return true;
                        if (/^(читать|читати|read|скачать|завантажити|в закладки)$/i.test(s)) return true;
                        return false;
                    };

                    const extractTeamName = (a) => {
                        const raw = (a.innerText || a.textContent || "").trim();
                        const lines = raw.split(/\r?\n/).map(l => l.trim()).filter(l => !isNoiseLine(l));
                        if (lines.length > 0) {
                            return lines[0];
                        }
                        const parent = a.parentElement;
                        if (parent) {
                            const pRaw = (parent.innerText || "").trim();
                            const pLines = pRaw.split(/\r?\n/).map(l => l.trim()).filter(l => !isNoiseLine(l));
                            if (pLines.length > 0 && pLines.length <= 3) {
                                return pLines[0];
                            }
                        }
                        return "";
                    };

                    const items = Array.from(document.querySelectorAll('a[href*="/read/"]'))
                        .map(a => {
                            const href = a.getAttribute('href');
                            if (!href) return null;
                            return {
                                href: href,
                                team: extractTeamName(a)
                            };
                        })
                        .filter(Boolean);

                    let clickedMore = false;
                    const keys = ["показать еще", "показать ещё", "загрузить еще", "показати ще"];
                    const btns = Array.from(document.querySelectorAll('button'));
                    for (const btn of btns) {
                        const txt = (btn.innerText || "").toLowerCase();
                        if (keys.some(k => txt.includes(k))) {
                            btn.click();
                            clickedMore = true;
                            break;
                        }
                    }

                    window.scrollBy(0, Math.max(Math.round(window.innerHeight * 1.8), 1400));
                    return {
                        items: items,
                        clickedMore: clickedMore,
                        moved: Math.abs(window.scrollY - prevY) > 2 || (document.body ? document.body.scrollHeight : 0) !== prevH
                    };
                """) or {}

                for entry in step_data.get('items', []):
                    href = entry.get('href', '')
                    team_name = entry.get('team', '')
                    if not href:
                        continue

                    parsed_href = urlparse(href)
                    qs = parse_qs(parsed_href.query)

                    if 'p' in qs:
                        del qs['p']

                    bid = qs.get('bid', [''])[0]
                    clean_query = urlencode(sorted(qs.items()), doseq=True)
                    clean_url = parsed_href._replace(query=clean_query).geturl()

                    if not clean_url.startswith('http'):
                        clean_url = f"{urlparse(url).scheme}://{urlparse(url).netloc}" + clean_url

                    if clean_url in seen_urls:
                        continue
                    seen_urls.add(clean_url)

                    parsed_path = urlparse(clean_url).path
                    parts = [p for p in parsed_path.split('/') if p]
                    vol, num = "1", "1"
                    for p in parts:
                        if p.startswith('v') and (p[1:].isdigit() or p[1:].replace('.', '', 1).isdigit()):
                            vol = p[1:]
                        elif p.startswith('c') and (p[1:].isdigit() or p[1:].replace('.', '', 1).isdigit()):
                            num = p[1:]

                    chapters_list.append(
                        make_chapter_entry(vol, num, clean_url, bid=bid, team=team_name)
                    )

                if step_data.get('clickedMore'):
                    time.sleep(random.uniform(0.3, 0.45))
                    same_pos_count = 0
                elif step_data.get('moved'):
                    same_pos_count = 0
                    time.sleep(random.uniform(0.14, 0.22))
                else:
                    same_pos_count += 1
                    if same_pos_count >= 5:
                        break
                    time.sleep(0.25)
            except Exception as e:
                if is_page_disconnected_error(e):
                    raise
                break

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

        bypass_age_warning(page)
        ensure_vertical_reading_mode(page, on_log=on_log, stop_event=stop_event)
        log(tr("log_getting_pages"), "info")

        # Спосіб 1: Через внутрішній API (Nuxt 3 / __DATA__ / __pg)
        images = _try_extract_images_from_api(page)
        if len(images) > 3:
            log(tr("log_total_pages", total=len(images)), "info")
            if on_total_pages:
                on_total_pages(len(images))
            if on_new_image:
                for idx, img_url in enumerate(images, 1):
                    on_new_image(idx, img_url)
            return images

        # Спосіб 2: Турбо-скролінг із атомарним JS-збором
        log(tr("log_turbo_scan"), "warn")

        try:
            page.scroll.to_top()
        except Exception as e:
            if is_page_disconnected_error(e):
                raise

        total_pages = 0
        images = []
        for _ in range(30):
            if stop_event and stop_event.is_set():
                return images

            time.sleep(0.15)
            api_imgs = _try_extract_images_from_api(page)
            if len(api_imgs) > 3:
                log(tr("log_total_pages", total=len(api_imgs)), "info")
                if on_total_pages:
                    on_total_pages(len(api_imgs))
                if on_new_image:
                    for idx, img_url in enumerate(api_imgs, 1):
                        on_new_image(idx, img_url)
                return api_imgs

            try:
                init_state = page.run_js(ATOMIC_SCAN_AND_SCROLL_JS, False, 2.0) or {}
                if init_state.get('totalPages', 0) > 1:
                    total_pages = init_state['totalPages']
                _append_valid_images(init_state.get('imgs', []), images, on_new_image)
            except Exception as e:
                if is_page_disconnected_error(e):
                    raise

            if total_pages > 1 or len(images) > 0:
                break

        if total_pages > 1:
            log(tr("log_total_pages", total=total_pages), "info")
            if on_total_pages:
                on_total_pages(total_pages)

        same_bottom_count = 0
        stall_retries = 0
        unknown_total_retries = 0

        for _ in range(600):
            if stop_event and stop_event.is_set():
                log(tr("log_chapter_scan_aborted"), "warn")
                break

            prev_len = len(images)
            try:
                state = page.run_js(ATOMIC_SCAN_AND_SCROLL_JS, True, 2.0) or {}
            except Exception as e:
                if is_page_disconnected_error(e):
                    raise
                break

            if total_pages == 0 and state.get('totalPages', 0) > 1:
                total_pages = state['totalPages']
                log(tr("log_total_pages", total=total_pages), "info")
                if on_total_pages:
                    on_total_pages(total_pages)

            _append_valid_images(state.get('imgs', []), images, on_new_image)

            if total_pages > 0 and len(images) >= total_pages:
                log(tr("log_collected_all_pages", count=len(images)), "success")
                break

            moved_down = abs(state.get('newY', 0) - state.get('prevY', 0)) > 2
            height_grew = state.get('newHeight', 0) > state.get('prevHeight', 0)
            got_new_images = len(images) > prev_len

            if moved_down or height_grew or got_new_images:
                same_bottom_count = 0
                time.sleep(random.uniform(0.14, 0.22))
            else:
                same_bottom_count += 1

                if same_bottom_count in (2, 5, 9):
                    try:
                        page.run_js('window.scrollBy(0, -350); setTimeout(() => window.scrollBy(0, 600), 60);')
                    except Exception as e:
                        if is_page_disconnected_error(e):
                            raise
                    time.sleep(0.22)
                elif same_bottom_count >= 12:
                    has_end_marker = state.get('hasEndMarker', False)

                    if total_pages > 0 and len(images) < total_pages and stall_retries < 35:
                        stall_retries += 1
                        if len(images) <= 3 and stall_retries in (1, 5):
                            if ensure_vertical_reading_mode(page, on_log=on_log, stop_event=stop_event):
                                same_bottom_count = 0
                                continue
                        if stall_retries % 3 == 1:
                            log(tr("log_waiting_pages", cur=len(images), total=total_pages), "warn")
                        try:
                            page.run_js('window.scrollBy(0, -450); setTimeout(() => window.scrollBy(0, 750), 80);')
                        except Exception as e:
                            if is_page_disconnected_error(e):
                                raise
                        same_bottom_count = 7
                        time.sleep(0.28)
                    elif total_pages == 0 and len(images) <= 2 and not has_end_marker and unknown_total_retries < 5:
                        unknown_total_retries += 1
                        log(tr("log_pages_still_loading", count=len(images)), "warn")
                        try:
                            page.run_js('window.scrollBy(0, -400); setTimeout(() => window.scrollBy(0, 800), 80);')
                        except Exception as e:
                            if is_page_disconnected_error(e):
                                raise
                        same_bottom_count = 6
                        time.sleep(0.3)
                    else:
                        if has_end_marker:
                            log(tr("log_end_marker"), "info")
                        break
                else:
                    time.sleep(random.uniform(0.18, 0.28))

        return images

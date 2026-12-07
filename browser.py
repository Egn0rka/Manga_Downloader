import time
import threading
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from DrissionPage import ChromiumPage, ChromiumOptions

try:
    from DrissionPage.errors import PageDisconnectedError, BrowserConnectError
except ImportError:
    PageDisconnectedError = Exception
    BrowserConnectError = Exception

from i18n import tr


def is_page_disconnected_error(err: Exception) -> bool:
    """Визначає, чи викликана помилка розривом CDP-з'єднання зі сторінкою або закриттям Chromium."""
    if isinstance(err, (PageDisconnectedError, BrowserConnectError)):
        return True
    msg = str(err).lower()
    return (
        "与页面的连接已断开" in msg
        or "connection to the page has been disconnected" in msg
        or ("disconnected" in msg and "page" in msg)
    )


def is_browser_alive(page) -> bool:
    """Перевіряє, чи активне з'єднання CDP з вкладкою Chromium."""
    if page is None:
        return False
    try:
        return bool(page.states.is_alive)
    except Exception:
        return False


def init_browser(on_log=None):
    if on_log:
        on_log(tr("log_init_browser"), "info")
    co = ChromiumOptions()
    co.set_argument("--disable-dev-shm-usage")
    co.set_argument("--hide-crash-restore-bubble")
    return ChromiumPage(co)

def sync_session_cookies(page, session: requests.Session | None):
    """Копіює актуальні куки з браузера (зокрема cf_clearance) у HTTP-сесію."""
    if page is None or session is None:
        return
    try:
        for cookie in page.cookies():
            if isinstance(cookie, dict) and "name" in cookie and "value" in cookie:
                session.cookies.set(
                    cookie["name"],
                    cookie["value"],
                    domain=cookie.get("domain", "")
                )
    except Exception:
        pass

def create_http_session(page, domain: str) -> requests.Session:
    """Створює HTTP-сесію з пулом з'єднань, автоповторами та куками з браузера."""
    session = requests.Session()

    retry_strategy = Retry(
        total=3,
        backoff_factor=0.8,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"]
    )
    adapter = HTTPAdapter(pool_connections=10, pool_maxsize=10, max_retries=retry_strategy)
    session.mount("https://", adapter)
    session.mount("http://", adapter)

    try:
        ua = page.run_js("return navigator.userAgent;") if page is not None else ""
    except Exception:
        ua = ""

    if not ua:
        ua = (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        )

    session.headers.update({
        "User-Agent": ua,
        "Referer": f"https://{domain}/",
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        "Accept-Language": "uk-UA,uk;q=0.9,ru;q=0.8,en-US;q=0.7,en;q=0.6"
    })

    sync_session_cookies(page, session)
    return session


def wait_for_cloudflare_check(
    page,
    on_log=None,
    stop_event: threading.Event | None = None,
    timeout: float = 25.0
) -> bool:
    """Чекає завершення перевірки безпеки Cloudflare / Turnstile на сторінці."""
    if page is None:
        return True

    logged = False
    tried_turnstile_click = False
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        if stop_event and stop_event.is_set():
            return False

        try:
            state = page.run_js(r"""
                const title = (document.title || '').toLowerCase();
                const text = (document.body ? document.body.innerText : '').toLowerCase();
                const markers = [
                    'триває перевірка безпеки',
                    'перевіряє, що ви не бот',
                    'проверка безопасности',
                    'checking your browser',
                    'just a moment',
                    'verify you are human',
                    'verifying you are human',
                    'attention required'
                ];
                const hasTextMarker = markers.some(m => title.includes(m) || text.includes(m));
                const hasChallengeEl = Boolean(
                    document.querySelector('#challenge-running, #challenge-stage, .cf-browser-verification, iframe[src*="challenges.cloudflare.com"]')
                );
                return {
                    blocked: hasTextMarker || hasChallengeEl,
                    hasIframe: Boolean(document.querySelector('iframe[src*="challenges.cloudflare.com"]'))
                };
            """) or {}
        except Exception as e:
            if is_page_disconnected_error(e):
                raise
            state = {}

        if not state.get("blocked"):
            if logged:
                time.sleep(0.6)
            return True

        if not logged:
            logged = True
            if on_log:
                on_log("Очікування завершення перевірки безпеки Cloudflare...", "warn")

        # Якщо з'явився віджет Turnstile і не пройшов автоматично за перші 3 секунди — пробуємо клікнути чекбокс
        if state.get("hasIframe") and not tried_turnstile_click and (deadline - time.monotonic()) < (timeout - 3.0):
            tried_turnstile_click = True
            try:
                cf_iframe = page.ele('css:iframe[src*="challenges.cloudflare.com"]', timeout=0.5)
                if cf_iframe:
                    cf_iframe.click(by_js=False)
            except Exception:
                pass

        time.sleep(0.45)

    return False


def bypass_age_warning(page):
    """Закриває вікна 18+ (з галочкою запам'ятовування) та AdBlock і ставить фоновий спостерігач."""
    try:
        clicked = page.run_js(r"""
            const dismissPopups = () => {
                const ageExactKeys = [
                    "мені є 18", "мне есть 18", "да, мне есть 18",
                    "вход", "да", "yes, i am", "i am over 18", "over 18"
                ];
                const agePartialKeys = ["есть 18", "є 18", "yes, i am", "over 18"];

                const adblockDismissKeys = [
                    "i will think about it",
                    "remind me later",
                    "continue without disabling",
                    "продолжить без отключения",
                    "продовжити без вимкнення"
                ];
                const adblockFallbackKeys = [
                    "i have disabled adblock",
                    "i disabled adblock",
                    "я отключил adblock",
                    "я вимкнув adblock"
                ];

                const isVisible = (el) => {
                    if (!el || el.closest('header, nav, footer')) return false;
                    const rect = el.getBoundingClientRect();
                    if (rect.width <= 0 || rect.height <= 0) return false;
                    const style = window.getComputedStyle(el);
                    return style.display !== 'none' && style.visibility !== 'hidden' && style.opacity !== '0';
                };

                // 1. Кнопка 18+ у темах Madara (webtoon.xyz / manga18fx)
                const adultBtn = document.querySelector('.btn-adult-confirm');
                if (isVisible(adultBtn)) {
                    adultBtn.click();
                    return 'age';
                }

                const candidates = Array.from(
                    document.querySelectorAll('button, a, [role="button"], input[type="button"], input[type="submit"]')
                ).filter(isVisible);

                // 2. Пошук кнопки підтвердження 18+ (і чекбокса "Больше не спрашивать" для Senkuro)
                for (const el of candidates) {
                    const txt = (el.innerText || el.value || "").replace(/\s+/g, ' ').trim().toLowerCase();
                    if (!txt || txt.length > 40) continue;
                    if (ageExactKeys.includes(txt) || agePartialKeys.some(k => txt.includes(k))) {
                        const rememberNodes = Array.from(document.querySelectorAll('label, span, div, input[type="checkbox"]'));
                        for (const node of rememberNodes) {
                            const rTxt = (node.innerText || '').trim().toLowerCase();
                            if (rTxt === 'больше не спрашивать' || rTxt === 'більше не питати' || rTxt === "don't ask again") {
                                const cb = node.querySelector('input[type="checkbox"]') ||
                                           (node.parentElement && node.parentElement.querySelector('input[type="checkbox"]'));
                                if (cb && !cb.checked) {
                                    cb.click();
                                } else if (!cb) {
                                    node.click();
                                }
                                break;
                            }
                        }
                        el.click();
                        return 'age';
                    }
                }

                // 3. Закриття банера AdBlock (пріоритет — без перезавантаження сторінки)
                for (const el of candidates) {
                    const txt = (el.innerText || el.value || "").replace(/\s+/g, ' ').trim().toLowerCase();
                    if (!txt || txt.length > 45) continue;
                    if (adblockDismissKeys.some(k => txt === k || txt.includes(k))) {
                        el.click();
                        return 'adblock';
                    }
                }

                // 4. Резервна кнопка AdBlock
                for (const el of candidates) {
                    const txt = (el.innerText || el.value || "").replace(/\s+/g, ' ').trim().toLowerCase();
                    if (!txt || txt.length > 45) continue;
                    if (adblockFallbackKeys.some(k => txt === k || txt.includes(k))) {
                        el.click();
                        return 'adblock';
                    }
                }

                return '';
            };

            if (!window.__dlPopupWatcherInstalled) {
                window.__dlPopupWatcherInstalled = true;
                const observer = new MutationObserver(() => dismissPopups());
                if (document.body) {
                    observer.observe(document.body, { childList: true, subtree: true, attributes: true });
                }
                const timer = setInterval(dismissPopups, 350);
                setTimeout(() => {
                    observer.disconnect();
                    clearInterval(timer);
                    window.__dlPopupWatcherInstalled = false;
                }, 25000);
            }

            return dismissPopups();
        """)
        if clicked:
            time.sleep(0.8 if clicked == 'age' else 0.4)
    except Exception as e:
        if is_page_disconnected_error(e):
            raise

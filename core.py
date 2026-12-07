import os
import time
import random
import threading
from urllib.parse import urlparse
from concurrent.futures import ThreadPoolExecutor
import requests

from i18n import tr
from browser import (
    is_page_disconnected_error,
    is_browser_alive,
    init_browser,
    create_http_session,
    bypass_age_warning,
)
from utils import (
    sanitize_folder_name,
    make_chapter_entry,
    resolve_team_display_name,
    filter_chapters_by_range,
)
from sites import (
    get_provider_for_url,
    is_supported_url,
    is_chapter_url,
    requires_age_verification,
    site_uses_browser,
)


def parse_slugs(url: str) -> tuple[str, str]:
    provider = get_provider_for_url(url)
    if provider:
        return provider.parse_slugs(url)
    parts = [p for p in urlparse(url).path.strip('/').split('/') if p]
    return (parts[0] if parts else "manga"), "chapter"


def build_direct_chapter_entry(url: str) -> dict:
    provider = get_provider_for_url(url)
    if provider:
        return provider.build_direct_chapter_entry(url)
    _, ch_slug = parse_slugs(url)
    return make_chapter_entry("?", ch_slug, url)


def extract_chapters_from_main_page(
    page,
    url: str,
    on_log=None,
    stop_event: threading.Event | None = None,
    session: requests.Session | None = None
) -> list[dict]:
    provider = get_provider_for_url(url)
    if not provider:
        return []
    active_session = session or create_http_session(page, urlparse(url).netloc)
    return provider.extract_chapters(
        page,
        url,
        on_log=on_log,
        stop_event=stop_event,
        session=active_session
    )


def extract_images_from_reader(
    page,
    url: str,
    on_new_image=None,
    on_total_pages=None,
    on_log=None,
    stop_event: threading.Event | None = None,
    session: requests.Session | None = None
) -> list[str]:
    provider = get_provider_for_url(url)
    if not provider:
        return []
    active_session = session or create_http_session(page, urlparse(url).netloc)
    return provider.extract_images(
        page,
        url,
        on_new_image=on_new_image,
        on_total_pages=on_total_pages,
        on_log=on_log,
        stop_event=stop_event,
        session=active_session
    )


def download_image(
    session: requests.Session,
    url: str,
    folder_path: str,
    index: int,
    on_page_done=None,
    stop_event: threading.Event | None = None
) -> bool:
    if stop_event and stop_event.is_set():
        return False

    tmp_filepath = ""
    try:
        ext = url.split('.')[-1].split('?')[0]
        if len(ext) > 4 or not ext.isalnum():
            ext = 'jpg'

        filename = f"{index:03d}.{ext}"
        filepath = os.path.join(folder_path, filename)
        tmp_filepath = filepath + ".part"

        if os.path.exists(filepath) and os.path.getsize(filepath) > 0:
            if on_page_done:
                on_page_done(True)
            return True

        time.sleep(random.uniform(0.04, 0.12))

        if stop_event and stop_event.is_set():
            return False

        response = session.get(url, stream=True, timeout=15)
        response.raise_for_status()

        with open(tmp_filepath, 'wb') as f:
            for chunk in response.iter_content(1024 * 64):
                if stop_event and stop_event.is_set():
                    f.close()
                    if os.path.exists(tmp_filepath):
                        os.remove(tmp_filepath)
                    return False
                if chunk:
                    f.write(chunk)

        os.replace(tmp_filepath, filepath)

        if on_page_done:
            on_page_done(True)
        return True
    except Exception:
        if tmp_filepath and os.path.exists(tmp_filepath):
            try:
                os.remove(tmp_filepath)
            except Exception:
                pass
        if on_page_done:
            on_page_done(False)
        return False


def download_single_chapter(
    page,
    session: requests.Session,
    ch_url: str,
    base_save_dir: str,
    branch_folder: str = "",
    chapter_slug_override: str = "",
    manga_slug_override: str = "",
    on_total_pages=None,
    on_page_done=None,
    on_log=None,
    stop_event: threading.Event | None = None
) -> dict:
    def log(msg, level="info"):
        if on_log:
            on_log(msg, level)

    provider = get_provider_for_url(ch_url)
    active_session = session or create_http_session(page, urlparse(ch_url).netloc)

    manga_slug, parsed_chapter_slug = parse_slugs(ch_url)
    if manga_slug_override:
        manga_slug = sanitize_folder_name(manga_slug_override)
    chapter_slug = chapter_slug_override or parsed_chapter_slug

    if provider is not None:
        manga_slug, chapter_slug = provider.resolve_chapter_metadata(
            active_session,
            ch_url,
            manga_slug,
            chapter_slug,
            has_manga_override=bool(manga_slug_override),
            has_chapter_override=bool(chapter_slug_override),
            stop_event=stop_event,
        )

    def resolve_save_dir(current_ch_slug: str) -> str:
        if branch_folder:
            return os.path.join(
                base_save_dir,
                manga_slug,
                sanitize_folder_name(branch_folder),
                current_ch_slug
            )
        return os.path.join(base_save_dir, manga_slug, current_ch_slug)

    save_dir = resolve_save_dir(chapter_slug)

    dir_ready = False
    submitted_count = 0
    completed_count = 0
    saved_count = 0
    known_total = 0
    lock = threading.Lock()
    workers = provider.download_workers if provider else 5

    def notify_progress():
        if on_page_done:
            on_page_done(completed_count, max(known_total, submitted_count))

    with ThreadPoolExecutor(max_workers=workers) as executor:
        def handle_total_pages(total: int):
            nonlocal known_total
            with lock:
                known_total = total
                if on_total_pages:
                    on_total_pages(max(known_total, submitted_count))
                notify_progress()

        def handle_page_finished(ok: bool):
            nonlocal completed_count, saved_count
            with lock:
                completed_count += 1
                if ok:
                    saved_count += 1
                notify_progress()

        def handle_new_image(idx: int, img_url: str):
            nonlocal dir_ready, submitted_count, chapter_slug, save_dir
            with lock:
                if not dir_ready:
                    if not chapter_slug_override and provider is not None:
                        chapter_slug = provider.on_first_image_loaded(page, ch_url, chapter_slug)
                        save_dir = resolve_save_dir(chapter_slug)
                    os.makedirs(save_dir, exist_ok=True)
                    dir_ready = True
                submitted_count += 1
                if on_total_pages:
                    on_total_pages(max(known_total, submitted_count))
                notify_progress()
            executor.submit(
                download_image,
                active_session,
                img_url,
                save_dir,
                idx,
                handle_page_finished,
                stop_event
            )

        try:
            images = extract_images_from_reader(
                page,
                ch_url,
                on_new_image=handle_new_image,
                on_total_pages=handle_total_pages,
                on_log=on_log,
                stop_event=stop_event,
                session=active_session
            )
        except PermissionError as e:
            log(tr("log_perm_err", err=e), "error")
            return {
                "ok": False,
                "status": "failed",
                "reason_key": "fail_reason_perm",
                "reason_kwargs": {"err": str(e)},
                "saved": 0,
                "expected": 0,
                "save_dir": save_dir
            }
        except Exception as e:
            if is_page_disconnected_error(e):
                raise
            log(tr("log_chapter_proc_err", url=ch_url, err=e), "error")
            return {
                "ok": False,
                "status": "failed",
                "reason_key": "fail_reason_exception",
                "reason_kwargs": {"err": str(e)},
                "saved": 0,
                "expected": 0,
                "save_dir": save_dir
            }

        if stop_event and stop_event.is_set():
            return {
                "ok": False,
                "status": "stopped",
                "reason_key": "",
                "reason_kwargs": {},
                "saved": saved_count,
                "expected": max(known_total, submitted_count),
                "save_dir": save_dir
            }

        if not images:
            log(tr("log_no_images_found", url=ch_url), "error")
            return {
                "ok": False,
                "status": "failed",
                "reason_key": "fail_reason_no_images",
                "reason_kwargs": {},
                "saved": 0,
                "expected": 0,
                "save_dir": save_dir
            }

        with lock:
            if on_total_pages:
                on_total_pages(submitted_count)
            notify_progress()

    if stop_event and stop_event.is_set():
        return {
            "ok": False,
            "status": "stopped",
            "reason_key": "",
            "reason_kwargs": {},
            "saved": saved_count,
            "expected": max(known_total, submitted_count),
            "save_dir": save_dir
        }

    expected_total = max(known_total, submitted_count)

    if saved_count == 0:
        reason_kwargs = {"total": expected_total}
        log(tr("fail_reason_zero_saved", **reason_kwargs), "error")
        return {
            "ok": False,
            "status": "failed",
            "reason_key": "fail_reason_zero_saved",
            "reason_kwargs": reason_kwargs,
            "saved": 0,
            "expected": expected_total,
            "save_dir": save_dir
        }

    if saved_count < submitted_count:
        reason_kwargs = {
            "saved": saved_count,
            "total": expected_total,
            "failed": submitted_count - saved_count
        }
        log(tr("fail_reason_http_pages", **reason_kwargs), "warn")
        return {
            "ok": False,
            "status": "partial",
            "reason_key": "fail_reason_http_pages",
            "reason_kwargs": reason_kwargs,
            "saved": saved_count,
            "expected": expected_total,
            "save_dir": save_dir
        }

    if known_total > 0 and submitted_count < known_total:
        reason_kwargs = {
            "saved": saved_count,
            "total": known_total
        }
        log(tr("fail_reason_slow_load", **reason_kwargs), "warn")
        return {
            "ok": False,
            "status": "partial",
            "reason_key": "fail_reason_slow_load",
            "reason_kwargs": reason_kwargs,
            "saved": saved_count,
            "expected": known_total,
            "save_dir": save_dir
        }

    log(tr("log_downloaded_to", path=save_dir), "success")
    return {
        "ok": True,
        "status": "ok",
        "reason_key": "",
        "reason_kwargs": {},
        "saved": saved_count,
        "expected": expected_total,
        "save_dir": save_dir
    }

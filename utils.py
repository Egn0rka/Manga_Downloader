import re
import time
import threading
from i18n import tr


def sanitize_folder_name(name: str) -> str:
    """Очищує назву папки (напр. нік команди перекладу) від заборонених символів ОС."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name or "").strip().rstrip('.')
    return cleaned if cleaned else "branch"


def sleep_interruptible(seconds: float, stop_event: threading.Event | None = None):
    deadline = time.monotonic() + max(0.0, seconds)
    while time.monotonic() < deadline:
        if stop_event and stop_event.is_set():
            return
        time.sleep(min(0.2, deadline - time.monotonic()))


def make_chapter_entry(vol: str, ch_num: str, url: str, bid: str = "", team: str = "") -> dict:
    try:
        vol_float = float(vol)
    except ValueError:
        vol_float = 0.0

    try:
        num_float = float(ch_num)
    except ValueError:
        num_float = 0.0

    raw_team = (team or "").strip()
    is_default_team = not raw_team and not bid
    if raw_team:
        clean_team = raw_team
    elif bid:
        clean_team = tr("branch_numbered", bid=bid)
    else:
        clean_team = tr("default_branch")

    branch_key = f"bid:{bid}" if bid else f"team:{raw_team or 'default'}"

    return {
        'vol': vol,
        'vol_float': vol_float,
        'num': ch_num,
        'num_float': num_float,
        'bid': bid,
        'raw_team': raw_team,
        'is_default_team': is_default_team,
        'team': clean_team,
        'branch_key': branch_key,
        'url': url
    }


def resolve_team_display_name(ch: dict) -> str:
    """Повертає актуальну локалізовану назву перекладача для запису глави."""
    raw_team = ch.get("raw_team", "").strip()
    if raw_team:
        return raw_team
    bid = ch.get("bid", "")
    if bid:
        return tr("branch_numbered", bid=bid)
    return tr("default_branch")


def filter_chapters_by_range(
    chapters_list: list[dict],
    user_input: str,
    branch_key: str | None = None
) -> list[dict]:
    pool = chapters_list
    if branch_key:
        pool = [ch for ch in chapters_list if ch.get('branch_key') == branch_key]

    user_input = user_input.strip().lower()
    if user_input == 'all':
        return pool

    match_range = re.match(r'^([\d\.]+)\s*-\s*([\d\.]+)$', user_input)
    if match_range:
        try:
            start_num = float(match_range.group(1))
            end_num = float(match_range.group(2))
            if start_num > end_num:
                start_num, end_num = end_num, start_num
            return [ch for ch in pool if start_num <= ch['num_float'] <= end_num]
        except ValueError:
            pass

    try:
        single_num = float(user_input)
        return [ch for ch in pool if ch['num_float'] == single_num]
    except ValueError:
        pass

    return []
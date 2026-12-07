from abc import ABC, abstractmethod
import threading
import requests
from utils import make_chapter_entry


class BaseSiteProvider(ABC):
    """Базовий контракт для будь-якого сайту / рушія."""

    name: str = "base"
    uses_browser: bool = True
    download_workers: int = 5

    @abstractmethod
    def matches(self, url: str) -> bool:
        """Повертає True, якщо URL належить цьому сайту."""

    @abstractmethod
    def is_chapter_url(self, url: str) -> bool:
        """Повертає True, якщо URL веде одразу на читалку глави."""

    def requires_age_verification(self, url: str) -> bool:
        """Чи потрібне ручне підтвердження 18+ перед скануванням."""
        return False

    @abstractmethod
    def parse_slugs(self, url: str) -> tuple[str, str]:
        """Повертає (manga_slug, chapter_slug) для формування шляхів збереження."""

    def build_direct_chapter_entry(self, url: str) -> dict:
        """Формує об'єкт глави при прямому завантаженні за посиланням на главу."""
        _, ch_slug = self.parse_slugs(url)
        return make_chapter_entry("?", ch_slug, url)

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
        """Додаткове уточнення (manga_slug, chapter_slug) через API перед створенням папок."""
        return manga_slug, chapter_slug

    def on_first_image_loaded(self, page, ch_url: str, current_chapter_slug: str) -> str:
        """Хук при отриманні першої сторінки (дозволяє уточнити назву папки глави зі сторінки)."""
        return current_chapter_slug

    @abstractmethod
    def extract_chapters(
        self,
        page,
        url: str,
        on_log=None,
        stop_event: threading.Event | None = None,
        session: requests.Session | None = None
    ) -> list[dict]:
        """Повертає відсортований список глав тайтла."""

    @abstractmethod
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
        """Збирає URL зображень глави та передає їх у on_new_image по мірі знаходження."""
from sites.base import BaseSiteProvider
from sites.mangadex import MangaDexProvider
from sites.senkuro import SenkuroProvider
from sites.madara import MadaraProvider
from sites.lib_social import LibSocialProvider

# Реєстр усіх активних провайдерів (щоб додати новий сайт — імпортуй клас і додай у цей список)
PROVIDERS: list[BaseSiteProvider] = [
    MangaDexProvider(),
    SenkuroProvider(),
    MadaraProvider(),
    LibSocialProvider(),
]


def get_provider_for_url(url: str) -> BaseSiteProvider | None:
    for provider in PROVIDERS:
        if provider.matches(url):
            return provider
    return None


def is_supported_url(url: str) -> bool:
    return get_provider_for_url(url) is not None


def is_chapter_url(url: str) -> bool:
    provider = get_provider_for_url(url)
    return provider.is_chapter_url(url) if provider else False


def requires_age_verification(url: str) -> bool:
    provider = get_provider_for_url(url)
    return provider.requires_age_verification(url) if provider else False


def site_uses_browser(url: str) -> bool:
    provider = get_provider_for_url(url)
    return provider.uses_browser if provider else True
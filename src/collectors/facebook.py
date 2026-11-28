import hashlib
import logging
import random
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse, urlunparse

import requests
from playwright.sync_api import BrowserContext, Locator, Page, Playwright, sync_playwright


class FacebookAuthError(RuntimeError):
    """Raised when the persistent Facebook session is logged out or checkpointed."""


@dataclass
class CollectedPost:
    platform: str
    external_post_id: str
    group_name: str
    post_url: str
    hebrew_text: str
    image_paths: list[str] = field(default_factory=list)


PRIVATE_OR_UNAVAILABLE_MARKERS = (
    "this content isn't available right now",
    "this page isn't available",
    "you must join this group to see",
    "membership pending",
    "your request to join is pending",
    "תוכן זה אינו זמין כרגע",
    "הדף הזה אינו זמין",
    "הצטרפותך ממתינה לאישור",
    "עליך להצטרף לקבוצה",
)

LOGIN_WALL_MARKERS = (
    "you must log in to continue",
    "log in or sign up",
    "התחבר כדי להמשיך",
    "התחברות לפייסבוק",
)


def _clean_url(raw_url: str) -> str:
    parsed = urlparse(raw_url)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", ""))


def _extract_post_id_and_url(
    article: Locator, group_url: str, fallback_text: str
) -> tuple[str, str]:
    """Find a canonical post permalink inside the article, or fall back to a content hash."""
    clean_group = _clean_url(group_url).rstrip("/")
    links = article.locator("a[href]")
    count = min(links.count(), 25)

    for i in range(count):
        href = links.nth(i).get_attribute("href") or ""
        if href.startswith("/"):
            href = "https://www.facebook.com" + href

        match = re.search(r"/groups/[^/]+/(?:posts|permalink)/(\d+)", href)
        if match:
            post_id = match.group(1)
            return post_id, _clean_url(href)

        fbid_match = re.search(r"story_fbid=(\d+)", href)
        if fbid_match:
            post_id = fbid_match.group(1)
            return post_id, f"{clean_group}/posts/{post_id}/"

    normalized = re.sub(r"\s+", " ", fallback_text).strip()[:400]
    digest = hashlib.sha256(f"{clean_group}:{normalized}".encode("utf-8")).hexdigest()[:20]
    return f"hash_{digest}", clean_group


def _expand_see_more(article: Locator) -> None:
    """Click 'See more' / 'עוד' buttons inside a post so truncated Hebrew text expands."""
    for label in ("See more", "עוד"):
        buttons = article.locator(f'[role="button"]:has-text("{label}")')
        for i in range(min(buttons.count(), 3)):
            btn = buttons.nth(i)
            try:
                if btn.is_visible(timeout=500):
                    btn.click(timeout=1000)
                    time.sleep(0.3)
            except Exception:
                continue


def _is_comment_article(article: Locator) -> bool:
    """Return True if this [role='article'] element is a comment/reply rather than a main post."""
    try:
        if article.locator("xpath=ancestor::*[@role='article']").count() > 0:
            return True
    except Exception:
        pass

    try:
        aria_label = (article.get_attribute("aria-label") or "").lower()
        if any(word in aria_label for word in ("comment", "reply", "תגובה", "תגובות")):
            return True
    except Exception:
        pass

    return False


def _download_post_images(
    article: Locator,
    post_id: str,
    tmp_dir: Path,
    logger: logging.Logger,
    max_images: int = 3,
) -> list[str]:
    """Download substantial post/flyer images while skipping small avatars and UI icons."""
    tmp_dir.mkdir(parents=True, exist_ok=True)
    saved_paths: list[str] = []
    seen_srcs: set[str] = set()

    imgs = article.locator("img")
    count = min(imgs.count(), 15)

    for i in range(count):
        if len(saved_paths) >= max_images:
            break

        img = imgs.nth(i)
        try:
            src = img.get_attribute("src") or ""
            if not src.startswith("http") or src in seen_srcs:
                continue
            if "emoji.php" in src or "static.xx.fbcdn.net" in src:
                continue

            box = img.bounding_box()
            if box and (box["width"] < 140 or box["height"] < 140):
                continue

            seen_srcs.add(src)
            resp = requests.get(src, timeout=15)
            resp.raise_for_status()

            content_type = resp.headers.get("Content-Type", "").lower()
            ext = (
                ".png"
                if "png" in content_type
                else ".webp" if "webp" in content_type else ".jpg"
            )
            out_path = tmp_dir / f"{post_id}_{len(saved_paths)}{ext}"
            out_path.write_bytes(resp.content)
            saved_paths.append(str(out_path))
        except Exception as exc:
            logger.debug("Skipped image on post %s: %s", post_id, exc)

    return saved_paths


def _check_page_access(page: Page, group_name: str, logger: logging.Logger) -> bool:
    """
    Returns True if the group feed is accessible.
    Raises FacebookAuthError if logged out.
    Returns False if the specific group is private/pending/unavailable.
    """
    current_url = page.url.lower()
    if "/login" in current_url or "checkpoint" in current_url:
        raise FacebookAuthError("Facebook session expired or hit a security checkpoint.")

    body_text = (page.locator("body").inner_text(timeout=5000) or "").lower()

    if page.locator('input[name="email"]').count() > 0 or any(
        marker in body_text for marker in LOGIN_WALL_MARKERS
    ):
        raise FacebookAuthError(
            "Facebook login wall detected. Run with --login to refresh session."
        )

    if any(marker in body_text for marker in PRIVATE_OR_UNAVAILABLE_MARKERS):
        logger.warning(
            "[SKIP] Group '%s' is private, pending admin approval, or unavailable.",
            group_name,
        )
        return False

    return True


def _clear_stale_profile_locks(profile_dir: Path, logger: logging.Logger) -> int:
    """Remove stale Chromium lock/singleton files in a closed browser profile."""
    if not profile_dir.exists():
        return 0

    removed = 0
    for pattern in ("Singleton*", "*.lock", "DevToolsActivePort"):
        for path in profile_dir.glob(pattern):
            try:
                if path.is_symlink() or path.is_file():
                    path.unlink(missing_ok=True)
                    removed += 1
            except Exception as exc:
                logger.debug("Could not remove lock file %s: %s", path, exc)

    if removed:
        logger.info("Cleared %d stale browser lock file(s) from %s.", removed, profile_dir)
    return removed


def _launch_browser_context(
    p: Playwright,
    profile_dir: Path,
    headless: bool,
    logger: logging.Logger,
    locale: Optional[str] = None,
) -> BrowserContext:
    """Launch a persistent browser context using system Chrome when available."""
    launch_kwargs: dict = {
        "user_data_dir": str(profile_dir),
        "headless": headless,
        "viewport": {"width": 1280, "height": 900},
        "args": ["--disable-blink-features=AutomationControlled"],
        "ignore_default_args": ["--enable-automation"],
    }
    if locale:
        launch_kwargs["locale"] = locale

    try:
        return p.chromium.launch_persistent_context(channel="chrome", **launch_kwargs)
    except Exception as exc:
        logger.debug("Falling back to bundled Chromium (%s)", exc)
        return p.chromium.launch_persistent_context(**launch_kwargs)


def run_interactive_login(profile_dir: Path, logger: logging.Logger) -> None:
    """Opens a visible browser so the user can log into Facebook once."""
    profile_dir.mkdir(parents=True, exist_ok=True)
    _clear_stale_profile_locks(profile_dir, logger)
    logger.info("Opening browser for manual Facebook login. Close the window when finished.")
    with sync_playwright() as p:
        context = _launch_browser_context(p, profile_dir, headless=False, logger=logger)
        page = context.pages[0] if context.pages else context.new_page()
        page.goto("https://www.facebook.com/", wait_until="domcontentloaded")
        print(
            "\n>>> Log into Facebook in the opened browser window, then close the browser window when done. <<<\n"
        )
        try:
            page.wait_for_event("close", timeout=0)
        except Exception:
            pass
        context.close()
    logger.info("Facebook browser session saved to %s", profile_dir)


def scrape_facebook_groups(
    sources: list[dict],
    profile_dir: Path,
    tmp_image_dir: Path,
    has_seen_fn: Callable[[str, str], bool],
    logger: logging.Logger,
    headless: bool = True,
    consecutive_seen_limit: int = 3,
    max_scrolls: int = 6,
) -> list[CollectedPost]:
    """Collects unseen posts from enabled Facebook groups using a persistent session."""
    fb_sources = [
        s for s in sources if s.get("enabled", True) and s.get("platform") == "facebook_group"
    ]
    if not fb_sources:
        logger.info("No enabled Facebook group sources found.")
        return []

    collected: list[CollectedPost] = []
    seen_in_this_run: set[str] = set()

    with sync_playwright() as p:
        context = _launch_browser_context(
            p, profile_dir, headless=headless, logger=logger, locale="he-IL"
        )
        try:
            page = context.pages[0] if context.pages else context.new_page()

            for source in fb_sources:
                group_name = source.get("name", source["url"])
                group_url = source["url"]
                logger.info("Checking group: %s", group_name)

                try:
                    page.goto(group_url, wait_until="domcontentloaded", timeout=30_000)
                    time.sleep(random.uniform(2.5, 4.5))
                except Exception as exc:
                    logger.warning("[SKIP] Failed to load group '%s': %s", group_name, exc)
                    continue

                if not _check_page_access(page, group_name, logger):
                    continue

                resolved_group_url = page.url
                consecutive_seen = 0
                group_new_count = 0

                for scroll_idx in range(max_scrolls):
                    articles = page.locator('[role="feed"] [role="article"], [role="article"]')
                    article_count = articles.count()

                    if article_count == 0 and scroll_idx == 0:
                        logger.warning(
                            "[SKIP] No posts rendered for '%s' (group may be private/empty or layout changed).",
                            group_name,
                        )
                        break

                    for idx in range(article_count):
                        article = articles.nth(idx)
                        if _is_comment_article(article):
                            continue

                        try:
                            _expand_see_more(article)
                            raw_text = (article.inner_text(timeout=2000) or "").strip()
                        except Exception:
                            continue

                        if len(raw_text) < 25:
                            continue

                        post_id, post_url = _extract_post_id_and_url(
                            article, resolved_group_url, raw_text
                        )
                        if post_id in seen_in_this_run:
                            continue
                        seen_in_this_run.add(post_id)

                        logger.debug(
                            "Extracted post %s in '%s': %r",
                            post_id,
                            group_name,
                            raw_text[:120],
                        )

                        if has_seen_fn("facebook_group", post_id):
                            consecutive_seen += 1
                            if consecutive_seen >= consecutive_seen_limit:
                                logger.info(
                                    "Reached %d consecutive already-seen posts in '%s'; moving to next group.",
                                    consecutive_seen_limit,
                                    group_name,
                                )
                                break
                            continue

                        consecutive_seen = 0
                        image_paths = _download_post_images(
                            article, post_id, tmp_image_dir, logger
                        )

                        collected.append(
                            CollectedPost(
                                platform="facebook_group",
                                external_post_id=post_id,
                                group_name=group_name,
                                post_url=post_url,
                                hebrew_text=raw_text,
                                image_paths=image_paths,
                            )
                        )
                        group_new_count += 1

                    if consecutive_seen >= consecutive_seen_limit:
                        break

                    page.mouse.wheel(0, random.randint(1400, 2200))
                    time.sleep(random.uniform(2.0, 4.0))

                logger.info("Collected %d unseen post(s) from '%s'.", group_new_count, group_name)
                time.sleep(random.uniform(2.0, 4.0))
        finally:
            context.close()

    return collected
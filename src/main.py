import argparse
import json
import logging
import time
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

from dotenv import load_dotenv

from src.collectors.facebook import (
    FacebookAuthError,
    run_interactive_login,
    scrape_facebook_groups,
)
from src.notifiers.telegram import TelegramNotifier
from src.processors.analyzer import analyze_post
from src.storage.db import StateDB

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def setup_logging(log_dir: Path) -> logging.Logger:
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("acting_agent")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")

    file_handler = TimedRotatingFileHandler(
        log_dir / "agent.log", when="midnight", backupCount=14, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)

    logger.addHandler(file_handler)
    logger.addHandler(stream_handler)
    return logger


def _cleanup_images(image_paths: list[str]) -> None:
    for p in image_paths:
        try:
            Path(p).unlink(missing_ok=True)
        except Exception:
            pass


def _cleanup_stale_tmp_images(tmp_dir: Path, max_age_hours: float = 24.0) -> int:
    """Remove leftover temporary flyer images older than `max_age_hours`."""
    if not tmp_dir.exists():
        return 0
    cutoff = time.time() - (max_age_hours * 3600)
    removed = 0
    for file_path in tmp_dir.iterdir():
        try:
            if file_path.is_file() and file_path.stat().st_mtime < cutoff:
                file_path.unlink(missing_ok=True)
                removed += 1
        except Exception:
            pass
    return removed


def main() -> None:
    parser = argparse.ArgumentParser(description="Acting offer monitor")
    parser.add_argument("--login", action="store_true", help="Open browser to log into Facebook manually")
    parser.add_argument("--force", action="store_true", help="Ignore cooldown window")
    parser.add_argument("--dry-run", action="store_true", help="Analyze posts without sending Telegram alerts")
    parser.add_argument("--headed", action="store_true", help="Show browser window while scraping")
    parser.add_argument("--cooldown-hours", type=float, default=20.0, help="Hours between runs")
    parser.add_argument("--limit-groups", type=int, default=None, help="Only check the first N enabled groups")
    args = parser.parse_args()

    load_dotenv(PROJECT_ROOT / ".env")
    logger = setup_logging(PROJECT_ROOT / "logs")
    profile_dir = PROJECT_ROOT / "data" / "fb_profile"
    tmp_image_dir = PROJECT_ROOT / "data" / "images_tmp"

    if args.login:
        run_interactive_login(profile_dir, logger)
        return

    db = StateDB(PROJECT_ROOT / "data" / "state.db")

    cleaned_images = _cleanup_stale_tmp_images(tmp_image_dir, max_age_hours=24.0)
    db_cleanup = db.cleanup_older_than(days=60)
    if cleaned_images or any(db_cleanup.values()):
        logger.info(
            "Cleanup complete (stale_images=%d, db_60d=%s).",
            cleaned_images,
            db_cleanup,
        )

    if not args.force and db.is_within_cooldown(args.cooldown_hours):
        logger.info("Skipping run: last successful run was less than %.1f hours ago.", args.cooldown_hours)
        return

    run_id = db.start_run()
    notifier = TelegramNotifier()
    posts_seen = 0
    alerts_sent = 0

    try:
        criteria = json.loads((PROJECT_ROOT / "config" / "criteria.json").read_text(encoding="utf-8"))
        raw_sources = json.loads((PROJECT_ROOT / "config" / "sources.json").read_text(encoding="utf-8"))
        sources = raw_sources["sources"] if isinstance(raw_sources, dict) else raw_sources

        if args.limit_groups is not None:
            if args.limit_groups <= 0:
                logger.warning("--limit-groups must be a positive integer; ignoring.")
            else:
                enabled_sources = [s for s in sources if s.get("enabled", True)]
                sources = enabled_sources[: args.limit_groups]
                logger.info("Limiting run to the first %d enabled group(s).", len(sources))

        new_posts = scrape_facebook_groups(
            sources=sources,
            profile_dir=profile_dir,
            tmp_image_dir=tmp_image_dir,
            has_seen_fn=db.has_seen_post,
            logger=logger,
            headless=not args.headed,
        )

        for post in new_posts:
            posts_seen += 1
            try:
                analysis = analyze_post(
                    hebrew_text=post.hebrew_text,
                    criteria=criteria,
                    image_paths=post.image_paths,
                )
                is_match = analysis.is_acting_offer and analysis.is_relevant

                if is_match:
                    logger.info(
                        "[MATCH] Score %d/10 in '%s' | Reason: %s | %s",
                        analysis.relevance_score,
                        post.group_name,
                        analysis.decision_reason,
                        post.post_url,
                    )
                    if args.dry_run:
                        logger.info(
                            "[DRY-RUN] Would send offer (score %d/10) from '%s': %s",
                            analysis.relevance_score,
                            post.group_name,
                            post.post_url,
                        )
                    else:
                        notifier.send_offer(analysis, post.group_name, post.post_url)
                        db.record_delivery(
                            post.platform, post.external_post_id, notifier.name, status="sent"
                        )
                        alerts_sent += 1
                else:
                    logger.info(
                        "[REJECTED] acting=%s score=%d/10 in '%s' | Reason: %s | %s",
                        analysis.is_acting_offer,
                        analysis.relevance_score,
                        post.group_name,
                        analysis.decision_reason,
                        post.post_url,
                    )

                if not args.dry_run:
                    db.record_post(
                        platform=post.platform,
                        external_post_id=post.external_post_id,
                        group_name=post.group_name,
                        post_url=post.post_url,
                        is_acting_offer=analysis.is_acting_offer,
                        is_relevant=analysis.is_relevant,
                        relevance_score=analysis.relevance_score,
                        decision_reason=analysis.decision_reason,
                    )
            except Exception as post_exc:
                logger.exception("Failed processing post %s: %s", post.external_post_id, post_exc)
                if not args.dry_run:
                    db.record_delivery(
                        post.platform,
                        post.external_post_id,
                        notifier.name,
                        status="failed",
                        error_message=str(post_exc),
                    )
            finally:
                _cleanup_images(post.image_paths)

        db.finish_run(run_id, status="success", posts_seen=posts_seen, alerts_sent=alerts_sent)
        logger.info("Run #%d complete: scanned %d new post(s), sent %d alert(s).", run_id, posts_seen, alerts_sent)

    except FacebookAuthError as auth_exc:
        logger.error("Authentication required: %s", auth_exc)
        if not args.dry_run:
            try:
                notifier.send_status(f"Facebook login required: {auth_exc}")
            except Exception:
                pass
        db.finish_run(run_id, status="auth_required", posts_seen=posts_seen, alerts_sent=alerts_sent, notes=str(auth_exc))
    except Exception as exc:
        logger.exception("Run #%d failed: %s", run_id, exc)
        db.finish_run(run_id, status="failed", posts_seen=posts_seen, alerts_sent=alerts_sent, notes=str(exc))
        raise


if __name__ == "__main__":
    main()
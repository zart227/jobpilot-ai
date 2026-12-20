"""Upwork browser automation: login, saved session, scraping and proposal delivery."""

from __future__ import annotations

import asyncio
import os
import random
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse

import structlog
from playwright.async_api import Browser, BrowserContext, Page, Playwright, async_playwright

from app.config import get_settings
from app.services.upwork_chrome_guard import clear_cdp_busy_marker, write_cdp_busy_marker
from app.services.upwork_connects import (
    CONNECTS_HISTORY_URL,
    parse_upwork_connects_remaining,
    save_upwork_connects_remaining,
    upwork_connects_fields,
)
from app.utils.developer_profile import resolve_developer_profile
from app.utils.proxy import get_proxy_candidates, mask_proxy
from app.utils.storage_state import save_browser_storage_state

logger = structlog.get_logger(__name__)

LOGIN_URL = "https://www.upwork.com/ab/account-security/login"
HOME_URL = "https://www.upwork.com/"
VERIFY_URL = "https://www.upwork.com/nx/search/talent/"
MESSAGES_URL = "https://www.upwork.com/ab/messages/rooms/"
DESKTOP_VIEWPORT = {"width": 1440, "height": 900}
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"
)
DEBUG_DIR = Path("data/upwork_debug")
_send_lock = asyncio.Lock()
_CDP_PAGES: dict[int, list[Page]] = {}
_CDP_ASYNC_LOCK = asyncio.Lock()
_CDP_FILE_LOCK: _ExclusiveFileLock | None = None
_CDP_LOCK_HELD = False
_CDP_LOCK_TIMEOUT_SECONDS = 600.0


class UpworkApiError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, body: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.body = body

EMAIL_SELECTORS = (
    "#login_username",
    'input[name="login[username]"]',
    'input[type="email"]',
    '[data-test="login-username"]',
)
PASSWORD_SELECTORS = (
    "#login_password",
    'input[name="login[password]"]',
    'input[type="password"]',
    '[data-test="login-password"]',
)
CONTINUE_SELECTORS = (
    "#login_password_step_element",
    '[data-test="login-button"]',
    'button:has-text("Continue")',
    'button:has-text("Next")',
    'button[type="submit"]',
)
LOGIN_SUBMIT_SELECTORS = (
    "#login_show_password_step_element",
    '[data-test="login-button"]',
    'button:has-text("Log in")',
    'button:has-text("Continue")',
    'button[type="submit"]',
)
APPLY_SELECTORS = (
    '[data-test="apply-button"]',
    'button:has-text("Apply Now")',
    'a:has-text("Apply Now")',
    'button:has-text("Apply")',
    'a:has-text("Apply")',
)
PROPOSAL_TEXTAREA_SELECTORS = (
    'textarea[name="coverLetter"]',
    'textarea[placeholder*="cover letter" i]',
    'textarea[placeholder*="proposal" i]',
    '[data-test="cover-letter"] textarea',
    'textarea',
)
SUBMIT_PROPOSAL_SELECTORS = (
    '[data-test="submit-proposal"]',
    'button:has-text("Send for")',
    'button:has-text("Send proposal")',
    'button:has-text("Submit proposal")',
    'button:has-text("Send Proposal")',
    'button:has-text("Submit Proposal")',
)
SUCCESS_MARKERS = (
    "proposal sent",
    "proposal submitted",
    "proposal was submitted",
    "your proposal was sent",
    "your proposal was submitted",
    "proposal has been sent",
    "offer sent",
)
UPWORK_ORDER_CLOSED_ERROR = "Заказ закрыт на Upwork — отклики больше не принимаются"
_UPWORK_ORDER_CLOSED_MARKERS = (
    "this job is no longer available",
    "this job is closed",
    "job is no longer available",
    "this job is private",
)


def is_upwork_order_closed_error(error: str | None) -> bool:
    if not error:
        return False
    lowered = error.lower()
    if lowered.strip() == UPWORK_ORDER_CLOSED_ERROR.lower():
        return True
    return any(
        phrase in lowered
        for phrase in (
            "закрыт на upwork",
            "отклики больше не принимаются",
            "this job is no longer available",
            "job is no longer available",
            "this job is closed",
            "this job is private",
        )
    )


def _upwork_order_closed_in_body(body: str) -> bool:
    lowered = (body or "").lower()
    return any(marker in lowered for marker in _UPWORK_ORDER_CLOSED_MARKERS)


_UPWORK_SUBMITTED_MARKERS = (
    "you have already submitted a proposal",
    "already submitted a proposal",
)
_UPWORK_OPEN_APPLY_MARKERS = (
    "send a proposal",
    "submit a proposal",
    "apply now",
)


def classify_upwork_proposal_presence(body: str) -> str:
    """Classify a job page as already proposed, still open, or unknown."""
    lowered = (body or "").lower()
    if any(marker in lowered for marker in _UPWORK_SUBMITTED_MARKERS):
        return "submitted"
    if "view proposal" in lowered and not any(
        marker in lowered for marker in _UPWORK_OPEN_APPLY_MARKERS
    ):
        return "submitted"
    if any(marker in lowered for marker in _UPWORK_OPEN_APPLY_MARKERS):
        return "not_submitted"
    return "unknown"


async def _page_upwork_order_closed(page: Page) -> bool:
    try:
        return _upwork_order_closed_in_body(await page.inner_text("body") or "")
    except Exception as exc:
        logger.debug("Upwork closed-job probe failed", error=type(exc).__name__)
        return False


def upwork_browser_proxy_candidates(settings) -> list[str | None]:
    return list(get_proxy_candidates(settings, "openai")) or [None]


async def _first_visible(page: Page, selectors: tuple[str, ...], timeout_ms: int = 0):
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        for selector in selectors:
            locator = page.locator(selector).first
            try:
                if await locator.count() > 0 and await locator.is_visible():
                    return locator
            except Exception as exc:
                logger.debug("Upwork selector probe failed", error=type(exc).__name__)
                continue
        if time.monotonic() >= deadline:
            return None
        await page.wait_for_timeout(100)


async def _dismiss_apply_modals(page: Page) -> None:
    """Close Upwork onboarding dialogs that can cover the proposal form."""
    for _ in range(3):
        closed = False
        for selector in (".air3-modal-close", '.air3-modal button:has-text("Close")'):
            locator = page.locator(selector)
            for index in range(await locator.count()):
                item = locator.nth(index)
                if not await item.is_visible():
                    continue
                try:
                    await item.click()
                    closed = True
                    await page.wait_for_timeout(500)
                    break
                except Exception as exc:
                    logger.debug("Upwork modal close failed", error=type(exc).__name__)
                    continue
            if closed:
                break
        if not closed:
            return
        await page.wait_for_timeout(300)


async def _prepare_fixed_price_form(page: Page) -> None:
    """Select fixed-price project mode and a valid duration when required."""
    try:
        project_input = page.locator(
            'input[name="milestoneMode"][value="default"]'
        ).first
        if await project_input.count() > 0:
            for _ in range(6):
                if await project_input.is_checked():
                    break
                try:
                    await project_input.check(force=True)
                except Exception:
                    try:
                        await project_input.evaluate("(el) => el.click()")
                    except Exception:
                        pass
                await page.wait_for_timeout(500)
        duration_toggle = page.locator(
            '.fe-proposal-job-estimated-duration [role="combobox"]'
        ).first
        if await duration_toggle.count() > 0 and await duration_toggle.is_visible():
            await duration_toggle.click()
            await page.wait_for_timeout(500)
            options = page.locator('[role="option"]')
            if await options.count() > 0:
                preferred = options.filter(has_text="Less than 1 month").first
                target = preferred if await preferred.count() > 0 else options.first
                await target.click()
                await page.wait_for_timeout(500)
    except Exception as exc:
        logger.warning("Upwork fixed-price form preparation skipped", error=str(exc))


async def _decline_upwork_rate_increase(page: Page) -> bool:
    """Answer Upwork's required rate-increase question without scheduling one."""
    try:
        toggle = page.locator('[role="combobox"]').filter(
            has_text="Select a frequency"
        ).first
        if await toggle.count() == 0 or not await toggle.is_visible():
            return False
        await toggle.click()
        option = page.locator(
            '[role="option"]:visible, li:visible, button:visible'
        ).filter(has_text="Never").first
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            if await option.count() > 0:
                await option.click(timeout=3000)
                await page.wait_for_timeout(700)
                selected = page.locator('[role="combobox"]').filter(
                    has_text="Never"
                ).first
                if await selected.count() > 0:
                    return True
            await page.wait_for_timeout(150)
        return False
    except Exception as exc:
        logger.warning("Upwork rate increase decline skipped", error=str(exc))
        return False


_FORM_REJECTED_MARKERS = (
    "please fix the errors below",
    "please fix the following errors",
)
_INVALID_FIELD_LIMIT = 8
_VALUE_KINDS = frozenset({"combobox", "rate"})
# Cover letter and page HTML stay out: only the control Upwork rejected.
_UPWORK_INVALID_FIELDS_JS = r"""
() => {
  const firstLine = (text) => (text || "").replace(/\s+/g, " ").trim();
  const isCoverLetter = (el) => {
    if (!el || el.tagName === "TEXTAREA") return true;
    if (el.getAttribute("contenteditable") === "true") return true;
    const blob = (
      (el.id || "") + " " + (el.getAttribute("name") || "")
    ).toLowerCase();
    return blob.includes("cover");
  };
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden") return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const isPlaceholder = (text) => {
    const value = text.trim().toLowerCase();
    return !value || value === "select" || value === "choose"
      || value.startsWith("select ") || value.startsWith("choose ");
  };
  const labelFor = (el) => {
    const labelledBy = el.getAttribute("aria-labelledby");
    if (labelledBy) {
      const text = labelledBy.split(/\s+/).map((id) => {
        const node = document.getElementById(id);
        return node ? node.innerText : "";
      }).join(" ");
      const line = firstLine(text);
      if (line) return line.slice(0, 120);
    }
    const aria = el.getAttribute("aria-label");
    if (aria) return firstLine(aria).slice(0, 120);
    if (el.id && window.CSS && CSS.escape) {
      const explicit = document.querySelector(
        'label[for="' + CSS.escape(el.id) + '"]'
      );
      if (explicit) return firstLine(explicit.innerText).slice(0, 120);
    }
    let sibling = el.previousElementSibling;
    for (let i = 0; i < 3 && sibling; i += 1) {
      const nested = sibling.querySelector(
        "input, textarea, select, [role='combobox']"
      );
      const text = firstLine(sibling.innerText);
      if (!nested && text && text.length <= 80) return text.slice(0, 120);
      sibling = sibling.previousElementSibling;
    }
    return "";
  };
  const genericBanner = (text) => /please fix the errors/i.test(text);
  const errorNear = (el) => {
    let sibling = el.nextElementSibling;
    for (let i = 0; i < 3 && sibling; i += 1) {
      const hit = sibling.matches(
        ".air3-form-error, [role='alert'], [data-test*='error']"
      );
      const text = firstLine(sibling.innerText);
      if (hit && text && !genericBanner(text)) return text.slice(0, 200);
      sibling = sibling.nextElementSibling;
    }
    return "";
  };
  const kindFor = (el) => {
    if ((el.getAttribute("role") || "") === "combobox") return "combobox";
    const blob = (
      (el.id || "") + " " + (el.getAttribute("name") || "")
    ).toLowerCase();
    if (blob.includes("rate")) return "rate";
    return "control";
  };
  const valueOf = (el, kind) => {
    if (kind === "combobox") return firstLine(el.innerText).slice(0, 80);
    if (kind === "rate" && "value" in el) return firstLine(el.value).slice(0, 80);
    return "";
  };
  const seen = new Set();
  const found = [];
  const push = (el) => {
    if (!el || seen.has(el) || !isVisible(el) || isCoverLetter(el)) return;
    if (found.length >= 8) return;
    seen.add(el);
    const kind = kindFor(el);
    found.push({
      label: labelFor(el),
      id: (el.id || el.getAttribute("name") || "").slice(0, 80),
      error: errorNear(el),
      value: valueOf(el, kind),
      kind,
    });
  };
  document.querySelectorAll('[aria-invalid="true"]').forEach((el) => push(el));
  document.querySelectorAll('[role="combobox"]').forEach((el) => {
    if (isPlaceholder(firstLine(el.innerText))) push(el);
  });
  return found;
}
"""


def _compact_field_text(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _is_cover_letter_field(item: dict[str, Any]) -> bool:
    if str(item.get("kind") or "").lower() == "textarea":
        return True
    compact = " ".join(
        str(item.get(key) or "") for key in ("id", "label", "name")
    ).lower()
    compact = compact.replace(" ", "").replace("_", "").replace("-", "")
    return "coverletter" in compact or compact.startswith("cover")


def normalize_upwork_invalid_fields(raw: Any) -> list[dict[str, str]]:
    """Keep rejected controls. Drop the cover letter and non-rate free text."""
    if not isinstance(raw, list):
        return []
    fields: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in raw:
        if not isinstance(item, dict) or _is_cover_letter_field(item):
            continue
        label = _compact_field_text(item.get("label"), 120)
        ident = _compact_field_text(item.get("id") or item.get("name"), 80)
        error = _compact_field_text(item.get("error"), 200)
        if "please fix the errors" in error.lower():
            error = ""
        kind = _compact_field_text(item.get("kind"), 20).lower()
        value = ""
        if kind in _VALUE_KINDS:
            value = _compact_field_text(item.get("value"), 80)
        if not label and not ident and not error:
            continue
        key = (label.lower(), ident.lower())
        if key in seen:
            continue
        seen.add(key)
        fields.append(
            {"label": label, "id": ident, "error": error, "value": value, "kind": kind}
        )
        if len(fields) >= _INVALID_FIELD_LIMIT:
            break
    return fields


def format_upwork_invalid_field_lines(fields: Any) -> list[str]:
    """One operator line per rejected control, without the proposal text."""
    if not isinstance(fields, list):
        return []
    lines: list[str] = []
    for field in fields:
        if not isinstance(field, dict):
            continue
        label = _compact_field_text(field.get("label") or field.get("id"), 120) or "поле"
        value = _compact_field_text(field.get("value"), 80)
        error = _compact_field_text(field.get("error"), 200)
        if "please fix the errors" in error.lower():
            error = ""
        if value and error:
            lines.append(f"{label}: всё ещё {value} — {error}")
        elif value:
            lines.append(f"{label}: всё ещё {value}")
        elif error:
            lines.append(f"{label}: {error}")
        else:
            lines.append(label)
        if len(lines) >= _INVALID_FIELD_LIMIT:
            break
    return lines


def _proposal_form_rejected(
    body: str,
    validation_errors: list[Any],
    invalid_fields: list[dict[str, str]],
) -> bool:
    """A visible form rejection is a known failure, not an ambiguous send."""
    if invalid_fields:
        return True
    if any(str(item).strip() for item in validation_errors):
        return True
    lowered = body.lower()
    return any(marker in lowered for marker in _FORM_REJECTED_MARKERS)


def _proposal_validation_message(
    validation_errors: list[Any],
    invalid_fields: list[dict[str, str]],
) -> str:
    parts: list[str] = []
    errors_text = "; ".join(
        _compact_field_text(item, 300) for item in validation_errors if str(item).strip()
    )
    if errors_text:
        parts.append(errors_text)
    field_lines = format_upwork_invalid_field_lines(invalid_fields)
    if field_lines:
        parts.append("; ".join(field_lines))
    detail = " | ".join(parts)[:600] or "форма не прошла проверку"
    return f"Upwork отклонил форму отклика: {detail}"


async def _read_upwork_validation_errors(page: Page) -> list[str]:
    try:
        texts = await page.locator(
            ".air3-form-error, [data-test*=error], .air3-alert"
        ).all_inner_texts()
    except Exception as exc:
        logger.warning("Upwork validation text read failed", error=type(exc).__name__)
        return []
    cleaned = [
        _compact_field_text(item, 300) for item in texts if str(item).strip()
    ]
    return cleaned[:10]


async def _collect_upwork_invalid_fields(page: Page) -> list[dict[str, str]]:
    """Labels of controls Upwork rejected. The cover letter is not included."""
    try:
        raw = await page.evaluate(_UPWORK_INVALID_FIELDS_JS)
    except Exception as exc:
        logger.warning("Upwork invalid field read failed", error=type(exc).__name__)
        return []
    return normalize_upwork_invalid_fields(raw)


async def _confirm_submit_modal(page: Page) -> None:
    """Accept Upwork's sequential safety/policy confirmations after Send."""
    idle_rounds = 0
    for _ in range(10):
        handled = False
        modals = page.locator(".air3-modal")
        for index in range(await modals.count()):
            modal = modals.nth(index)
            if not await modal.is_visible():
                continue
            text = await modal.inner_text()
            if not any(
                marker in text
                for marker in (
                    "I understand Upwork",
                    "Yes, I understand",
                    "3 things you need to know",
                    "Stay safe",
                )
            ):
                continue
            checkbox = modal.locator('input[type="checkbox"]').first
            if await checkbox.count() > 0 and not await checkbox.is_checked():
                try:
                    await checkbox.evaluate("(el) => el.click()")
                except Exception:
                    label = modal.locator('label').filter(has_text="understand").first
                    if await label.count() > 0:
                        await label.click()
                await page.wait_for_timeout(400)
            for label in ("Continue", "Submit"):
                button = modal.locator(f'button:has-text("{label}")').first
                if (
                    await button.count() > 0
                    and await button.is_visible()
                    and not await button.is_disabled()
                ):
                    await button.click()
                    await page.wait_for_timeout(1500)
                    handled = True
                    break
            if handled:
                break
        if not handled:
            idle_rounds += 1
            if idle_rounds >= 2:
                return
        else:
            idle_rounds = 0
        await page.wait_for_timeout(500)


async def _click_first(page: Page, selectors: tuple[str, ...], timeout_ms: int = 0) -> bool:
    locator = await _first_visible(page, selectors, timeout_ms)
    if locator is None:
        return False
    try:
        await locator.click(timeout=5000)
        return True
    except Exception as exc:
        logger.warning("Upwork click failed", error=str(exc))
        return False


async def _save_debug_screenshot(page: Page, label: str) -> str | None:
    try:
        DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f")
        path = DEBUG_DIR / f"upwork_{label}_{stamp}.png"
        await page.screenshot(path=str(path), full_page=True)
        return str(path)
    except Exception as exc:
        logger.warning("Upwork debug screenshot failed", error=str(exc))
        return None


async def _is_blocked(page: Page) -> bool:
    try:
        title = (await page.title() or "").lower()
        if any(
            token in title
            for token in ("attention required", "just a moment", "access denied")
        ):
            return True
        body = (await page.inner_text("body") or "").lower()
        return any(
            token in body
            for token in (
                "sorry, you have been blocked",
                "unable to access upwork.com",
                "attention required",
            )
        )
    except Exception:
        return False


def _is_login_url(url: str) -> bool:
    lowered = (url or "").lower()
    return (
        "/login" in lowered
        or "account-security/login" in lowered
        or "/ab/account-security" in lowered
    )


async def _session_cookie_names(page: Page) -> set[str]:
    try:
        cookies = await page.context.cookies("https://www.upwork.com")
    except Exception:
        return set()
    return {str(cookie.get("name", "")) for cookie in cookies}


async def _has_session_cookies(page: Page) -> bool:
    names = await _session_cookie_names(page)
    return bool(names & {"auth_session", "master_access_token"})


async def _save_storage_state(page: Page) -> None:
    path_value = get_settings().upwork_storage_state.strip()
    if not path_value:
        return
    try:
        await save_browser_storage_state(page.context, Path(path_value))
        logger.info("Upwork storage state saved", path=path_value)
    except Exception as exc:
        logger.warning("Upwork storage state save failed", path=path_value, error=str(exc))


class _ExclusiveFileLock:
    """Cross-process lock so scrape, inbox and send do not share one Chrome at once."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fh: Any = None

    def acquire(self, timeout_seconds: float) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = os.fdopen(os.open(self.path, os.O_RDWR | os.O_CREAT), "r+b")
        if handle.seek(0, os.SEEK_END) == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        deadline = time.monotonic() + timeout_seconds
        while True:
            try:
                self._lock_handle(handle)
                self._fh = handle
                return
            except OSError:
                if time.monotonic() >= deadline:
                    handle.close()
                    raise TimeoutError("Upwork CDP lock timeout") from None
                time.sleep(0.1)

    def release(self) -> None:
        handle = self._fh
        self._fh = None
        if handle is None:
            return
        try:
            self._unlock_handle(handle)
        finally:
            handle.close()

    @staticmethod
    def _lock_handle(handle: Any) -> None:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    @staticmethod
    def _unlock_handle(handle: Any) -> None:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            return
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _cdp_lock_path() -> Path:
    storage_state = get_settings().upwork_storage_state.strip()
    if storage_state:
        return Path(storage_state).expanduser().resolve().parent / "upwork_cdp.lock"
    return Path("data/upwork_cdp.lock")


async def acquire_upwork_cdp_lock() -> None:
    """Wait until this process owns the shared Upwork Chrome session."""
    global _CDP_FILE_LOCK, _CDP_LOCK_HELD
    await _CDP_ASYNC_LOCK.acquire()
    lock = _ExclusiveFileLock(_cdp_lock_path())
    try:
        await asyncio.to_thread(lock.acquire, _CDP_LOCK_TIMEOUT_SECONDS)
    except Exception:
        _CDP_ASYNC_LOCK.release()
        raise
    try:
        write_cdp_busy_marker(lock.path)
    except Exception:
        await asyncio.to_thread(lock.release)
        _CDP_ASYNC_LOCK.release()
        raise
    _CDP_FILE_LOCK = lock
    _CDP_LOCK_HELD = True


async def release_upwork_cdp_lock() -> None:
    """Release the shared Upwork Chrome session lock if this process holds it."""
    global _CDP_FILE_LOCK, _CDP_LOCK_HELD
    if not _CDP_LOCK_HELD:
        return
    lock = _CDP_FILE_LOCK
    _CDP_FILE_LOCK = None
    _CDP_LOCK_HELD = False
    try:
        if lock is not None:
            try:
                clear_cdp_busy_marker(lock.path)
            finally:
                await asyncio.to_thread(lock.release)
    finally:
        if _CDP_ASYNC_LOCK.locked():
            _CDP_ASYNC_LOCK.release()


def _open_context_pages(page: Page) -> list[Page]:
    try:
        return [item for item in page.context.pages if not item.is_closed()]
    except Exception:
        return [page]


async def _keep_last_cdp_page(page: Page) -> None:
    """Keep one tab alive so closing the JobPilot page does not quit Chrome and CDP."""
    try:
        await page.goto("about:blank", wait_until="domcontentloaded", timeout=30000)
    except Exception as exc:
        logger.warning("Upwork keeper tab refresh failed", error=type(exc).__name__)
    logger.info("Upwork kept last Chrome tab open")


async def _close_tracked_cdp_pages(browser: Browser) -> None:
    for page in _CDP_PAGES.pop(id(browser), []):
        try:
            if len(_open_context_pages(page)) <= 1:
                await _keep_last_cdp_page(page)
                continue
            await page.close()
        except Exception as exc:
            logger.warning("Upwork CDP page close failed", error=type(exc).__name__)
    if not browser.contexts:
        return
    context = browser.contexts[0]
    if context.pages:
        return
    try:
        keeper = await context.new_page()
        await _keep_last_cdp_page(keeper)
    except Exception as exc:
        logger.warning("Upwork keeper tab recreate failed", error=type(exc).__name__)


async def launch_browser(*, proxy: str | None = None) -> tuple[Playwright, Browser, Page]:
    settings = get_settings()
    playwright = await async_playwright().start()
    browser: Browser | None = None
    locked = False
    try:
        if settings.upwork_cdp_url.strip():
            await acquire_upwork_cdp_lock()
            locked = True
            browser = await playwright.chromium.connect_over_cdp(
                settings.upwork_cdp_url.strip()
            )
            context = browser.contexts[0] if browser.contexts else await browser.new_context(
                viewport=DESKTOP_VIEWPORT,
                locale="en-US",
                user_agent=USER_AGENT,
                ignore_https_errors=True,
            )
            page = await context.new_page()
            _CDP_PAGES[id(browser)] = [page]
            logger.info("Upwork browser connected over CDP", url=settings.upwork_cdp_url)
            return playwright, browser, page
        browser = await playwright.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled"],
        )
        context_kwargs: dict[str, Any] = {
            "viewport": DESKTOP_VIEWPORT,
            "locale": "en-US",
            "user_agent": USER_AGENT,
            # Docker does not share the host's corporate root CA with Chromium.
            "ignore_https_errors": True,
        }
        if proxy:
            parsed = urlparse(proxy)
            proxy_config: dict[str, str] = {
                "server": f"{parsed.scheme}://{parsed.hostname}:{parsed.port}"
            }
            if parsed.username:
                proxy_config["username"] = parsed.username
            if parsed.password:
                proxy_config["password"] = parsed.password
            context_kwargs["proxy"] = proxy_config
            logger.info("Upwork browser using proxy", proxy_host=parsed.hostname)
        storage_state = settings.upwork_storage_state.strip()
        if storage_state and Path(storage_state).is_file():
            context_kwargs["storage_state"] = storage_state
            logger.info("Upwork browser using saved storage state", path=storage_state)
        context: BrowserContext = await browser.new_context(**context_kwargs)
        page = await context.new_page()
        return playwright, browser, page
    except BaseException:
        if browser is not None:
            if settings.upwork_cdp_url.strip():
                await _close_tracked_cdp_pages(browser)
            await browser.close()
        await playwright.stop()
        if locked:
            await release_upwork_cdp_lock()
        raise


async def close_browser(playwright: Playwright, browser: Browser) -> None:
    try:
        if get_settings().upwork_cdp_url.strip():
            await _close_tracked_cdp_pages(browser)
        else:
            await browser.close()
        await playwright.stop()
    finally:
        if get_settings().upwork_cdp_url.strip():
            await release_upwork_cdp_lock()


async def login(page: Page, email: str, password: str) -> bool:
    settings = get_settings()
    storage_state = settings.upwork_storage_state.strip()
    if storage_state and Path(storage_state).is_file():
        logger.info("Upwork using saved storage state, skipping network session check")
        return True

    if await _has_session_cookies(page):
        logger.info("Upwork session already active")
        await _save_storage_state(page)
        return True

    if not email or not password:
        if storage_state:
            logger.error(
                "Upwork login failed: saved session expired, re-export upwork_session.json"
            )
        else:
            logger.error("Upwork login failed: credentials are missing")
        return False

    try:
        await page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(2000)
        if await _is_blocked(page):
            logger.error("Upwork blocked automated access from this IP")
            return False

        email_locator = await _first_visible(page, EMAIL_SELECTORS, 20000)
        if email_locator is None:
            logger.error("Upwork login failed: email field not found", url=page.url)
            return False
        await email_locator.click()
        await email_locator.fill(email)

        password_locator = await _first_visible(page, PASSWORD_SELECTORS, 1000)
        if password_locator is None:
            if not await _click_first(page, CONTINUE_SELECTORS, 5000):
                logger.error("Upwork login failed: continue button not found")
                return False
            password_locator = await _first_visible(page, PASSWORD_SELECTORS, 15000)
        if password_locator is None:
            logger.error("Upwork login failed: password field not found", url=page.url)
            return False

        await password_locator.click()
        await password_locator.fill(password)
        if not await _click_first(page, LOGIN_SUBMIT_SELECTORS, 5000):
            logger.error("Upwork login failed: submit button not found")
            return False

        try:
            await page.wait_for_url(lambda url: not _is_login_url(url), timeout=30000)
        except Exception:
            logger.error("Upwork login failed: still on login/security page", url=page.url)
            return False
        await page.wait_for_timeout(2000)
        if await _is_blocked(page):
            logger.error("Upwork blocked automated access after login")
            return False
        if not await _has_session_cookies(page):
            logger.error("Upwork login failed: session cookies are missing", url=page.url)
            return False

        await _save_storage_state(page)
        logger.info("Upwork login successful", url=page.url)
        return True
    except Exception as exc:
        logger.error("Upwork login failed", error=str(exc), url=page.url)
        return False


async def open_messages_page(page: Page) -> bool:
    try:
        await page.goto(MESSAGES_URL, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(3000)
    except Exception as exc:
        logger.warning("Upwork messages page failed", error=str(exc))
        return False
    if _is_login_url(page.url):
        logger.warning("Upwork messages page requires login", url=page.url)
        return False
    if await _is_blocked(page):
        logger.warning("Upwork messages page blocked by Cloudflare")
        return False
    return True


async def _read_api_context(page: Page) -> dict[str, str]:
    """Read Upwork API identity. user_uid is HttpOnly, so cookies come from the browser jar."""
    evaluated: dict[str, str] = {}
    try:
        raw = await page.evaluate(
            """() => {
              let token = "";
              for (let i = 0; i < localStorage.length; i += 1) {
                const key = localStorage.key(i);
                if (key && key.endsWith("_api_token")) {
                  const value = localStorage.getItem(key) || "";
                  if (value) {
                    token = value;
                    break;
                  }
                }
              }
              const readCookie = (name) => {
                const prefix = name + "=";
                const part = document.cookie.split("; ").find((item) => item.startsWith(prefix));
                return part ? decodeURIComponent(part.slice(prefix.length)) : "";
              };
              return {
                token,
                orgId: readCookie("current_organization_uid"),
                userId: readCookie("user_uid"),
              };
            }"""
        )
        if isinstance(raw, dict):
            evaluated = {str(key): str(value or "") for key, value in raw.items()}
    except Exception as exc:
        logger.warning("Upwork API context page read failed", error=type(exc).__name__)
    cookies: list[dict[str, Any]] = []
    try:
        cookies = await page.context.cookies("https://www.upwork.com")
    except Exception as exc:
        logger.warning("Upwork API context cookie read failed", error=type(exc).__name__)
    cookie_map = {
        str(cookie.get("name") or ""): str(cookie.get("value") or "")
        for cookie in cookies
        if cookie.get("name")
    }
    return {
        "token": evaluated.get("token") or "",
        "orgId": cookie_map.get("current_organization_uid") or evaluated.get("orgId") or "",
        "userId": cookie_map.get("user_uid") or evaluated.get("userId") or "",
    }


async def wait_for_api_context(
    page: Page,
    *,
    timeout_ms: int = 20000,
) -> dict[str, str]:
    deadline = time.monotonic() + timeout_ms / 1000
    context: dict[str, str] = {}
    while True:
        try:
            context = await _read_api_context(page) or {}
        except Exception:
            context = {}
        if context.get("token") and context.get("orgId") and context.get("userId"):
            return context
        if time.monotonic() >= deadline:
            return context
        await page.wait_for_timeout(1000)


async def _api_request(
    page: Page,
    method: str,
    path: str,
    *,
    query: dict[str, Any] | None = None,
    body: Any = None,
    context: dict[str, str] | None = None,
) -> dict[str, Any]:
    api_context = context or await wait_for_api_context(page)
    if not api_context.get("token") or not api_context.get("orgId"):
        raise UpworkApiError("Upwork API token or organization is missing")
    params = dict(query or {})
    params.setdefault("callerOrgId", api_context["orgId"])
    url = f"{path}?{urlencode(params)}"
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Authorization": f"bearer {api_context['token']}",
        "vnd-eo-orguid": api_context["orgId"],
        "x-upwork-api-tenantid": api_context["orgId"],
        "x-upwork-accept-language": "en-US",
    }
    try:
        result = await page.evaluate(
            """async ({ method, url, body, headers }) => {
              const response = await fetch(url, {
                method,
                headers,
                credentials: "include",
                body: body === null || body === undefined ? undefined : JSON.stringify(body),
              });
              const text = await response.text();
              let data = null;
              try {
                data = text ? JSON.parse(text) : null;
              } catch (error) {
                data = null;
              }
              return { status: response.status, data, text: text.slice(0, 1000) };
            }""",
            {"method": method, "url": url, "body": body, "headers": headers},
        )
    except Exception as exc:
        raise UpworkApiError(f"Upwork API request failed: {exc}") from exc
    status = int(result.get("status") or 0)
    if status < 200 or status >= 300:
        raise UpworkApiError(
            f"Upwork API returned {status}",
            status=status,
            body=str(result.get("text") or ""),
        )
    return result


async def fetch_upwork_rooms(
    page: Page,
    *,
    limit: int = 50,
    context: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    result = await _api_request(
        page,
        "GET",
        "/api/v3/rooms/rooms/simplified",
        query={"limit": limit},
        context=context,
    )
    data = result.get("data")
    if isinstance(data, list):
        rooms = data
    elif isinstance(data, dict):
        rooms = data.get("rooms") or data.get("items") or data.get("results") or []
    else:
        rooms = []
    return [room for room in rooms if isinstance(room, dict)]


async def fetch_upwork_stories(
    page: Page,
    room_id: str,
    *,
    limit: int = 50,
    context: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    result = await _api_request(
        page,
        "GET",
        f"/api/v3/rooms/rooms/{room_id}/stories/simplified",
        query={"limit": limit},
        context=context,
    )
    data = result.get("data")
    if isinstance(data, list):
        stories = data
    elif isinstance(data, dict):
        stories = data.get("stories") or data.get("items") or data.get("results") or []
    else:
        stories = []
    return [story for story in stories if isinstance(story, dict)]


async def send_upwork_story(
    page: Page,
    room_id: str,
    text: str,
    *,
    context: dict[str, str] | None = None,
) -> tuple[bool, str | None, dict[str, Any] | None]:
    api_context = context or await wait_for_api_context(page)
    user_id = api_context.get("userId") or ""
    org_id = api_context.get("orgId") or ""
    if not user_id or not org_id:
        return False, "Не удалось определить пользователя Upwork", {
            "error_label": "upwork_identity_missing",
        }
    message_id = f"{user_id}-{int(time.time() * 1000)}-{random.randint(0, 9999)}"
    payload = {
        "roomId": room_id,
        "message": text,
        "messageId": message_id,
        "sourceClient": "thunder-web",
        "orgId": org_id,
        "userId": user_id,
        "actionType": "eo:post",
        "objectReferences": [{"objectType": "eo:message", "metadata": {}}],
    }
    try:
        result = await _api_request(
            page,
            "POST",
            f"/api/v3/rooms/rooms/{room_id}/stories",
            body=payload,
            context=api_context,
        )
    except UpworkApiError as exc:
        return False, str(exc), {
            "error_label": "upwork_send_failed",
            "status": exc.status,
            "body": exc.body[:500],
        }
    return True, None, {
        "platform": "upwork",
        "thread_id": room_id,
        "message_id": message_id,
        "status": result.get("status"),
    }


async def fetch_upwork_stories_for_room(
    room_id: str,
    *,
    limit: int = 50,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    settings = get_settings()
    playwright, browser, page = await launch_browser()
    try:
        if not await login(page, settings.upwork_email, settings.upwork_password):
            return [], {}
        if not await open_messages_page(page):
            return [], {}
        context = await wait_for_api_context(page)
        stories = await fetch_upwork_stories(page, room_id, limit=limit, context=context)
        return stories, context
    finally:
        await close_browser(playwright, browser)


async def _submit_proposal(
    page: Page,
    job_url: str,
    content: str,
) -> tuple[bool, str | None, dict[str, Any]]:
    steps: list[str] = []
    try:
        await page.goto(job_url, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(2500)
        steps.append("страница заказа открыта")
        if _is_login_url(page.url):
            return False, "Требуется вход в Upwork — проверьте сессию", {
                "job_url": job_url,
                "steps": steps,
                "error_label": "login_failed",
            }
        if await _is_blocked(page):
            return False, "Upwork заблокировал автоматический доступ (Cloudflare)", {
                "job_url": job_url,
                "steps": steps,
                "error_label": "access_blocked",
            }
        if await _page_upwork_order_closed(page):
            steps.append("заказ закрыт")
            return False, UPWORK_ORDER_CLOSED_ERROR, {
                "job_url": job_url,
                "steps": steps,
                "error_label": "order_closed",
            }

        if not await _click_first(page, APPLY_SELECTORS, 15000):
            if await _page_upwork_order_closed(page):
                steps.append("заказ закрыт")
                return False, UPWORK_ORDER_CLOSED_ERROR, {
                    "job_url": job_url,
                    "steps": steps,
                    "error_label": "order_closed",
                }
            return False, "Не найдена кнопка отклика на Upwork", {
                "job_url": job_url,
                "steps": steps,
                "error_label": "apply_button_missing",
            }
        steps.append("кнопка отклика нажата")
        await page.wait_for_timeout(3000)

        textarea = await _first_visible(page, PROPOSAL_TEXTAREA_SELECTORS, 60000)
        if textarea is None:
            return False, "Не найдено поле текста отклика на Upwork", {
                "job_url": job_url,
                "steps": steps,
                "error_label": "proposal_form_missing",
            }
        await _dismiss_apply_modals(page)
        await page.wait_for_timeout(1000)
        await _dismiss_apply_modals(page)
        await _prepare_fixed_price_form(page)
        fixed_mode = page.locator('input[name="milestoneMode"][value="default"]')
        if await fixed_mode.count() > 0:
            steps.append(
                f"by_project_checked={await fixed_mode.first.is_checked()}"
            )
        duration_box = page.locator(".fe-proposal-job-estimated-duration")
        if await duration_box.count() > 0:
            duration_text = (await duration_box.first.inner_text()).replace("\n", " ").strip()
            steps.append(f"duration={duration_text[:120]}")
        await textarea.click()
        await textarea.fill(content)
        steps.append("текст отклика заполнен")

        rate_locator = await _first_visible(
            page,
            (
                "#step-rate",
                'input[name*="rate" i]',
                'input[placeholder*="rate" i]',
                'input[data-test*="rate" i]',
            ),
            1000,
        )
        if rate_locator is not None:
            try:
                profile = resolve_developer_profile(get_settings(), "upwork")
                desired = int(profile["hourly_rate"])
                current = (await rate_locator.input_value()).replace("$", "").replace(",", "")
                if not current or float(current) != desired:
                    await rate_locator.click()
                    await page.keyboard.press("Control+A")
                    await page.keyboard.type(str(desired))
                    await page.keyboard.press("Tab")
                    await page.wait_for_timeout(300)
                steps.append("ставка заполнена")
            except Exception:
                pass

        if await _decline_upwork_rate_increase(page):
            steps.append("повышение ставки: не запланировано")
        await _dismiss_apply_modals(page)
        if not await _click_first(page, SUBMIT_PROPOSAL_SELECTORS, 10000):
            return False, "Не найдена кнопка отправки отклика на Upwork", {
                "job_url": job_url,
                "steps": steps,
                "error_label": "submit_button_missing",
            }
        steps.append("нажата кнопка отправки отклика")
        await page.wait_for_timeout(1500)
        await _confirm_submit_modal(page)
        await page.wait_for_timeout(4000)
        body = (await page.inner_text("body") or "").lower()
        if any(marker in body for marker in SUCCESS_MARKERS):
            debug = {
                "job_url": job_url,
                "steps": steps,
                "offer_action": "created",
                "dry_run": False,
                "platform": "upwork",
            }
            debug.update(await attach_upwork_connects_to_debug(page))
            return True, None, debug
        screenshot = await _save_debug_screenshot(page, "submit_unconfirmed")
        validation_errors = await _read_upwork_validation_errors(page)
        invalid_fields = await _collect_upwork_invalid_fields(page)
        if _proposal_form_rejected(body, validation_errors, invalid_fields):
            logger.info(
                "Upwork proposal form rejected",
                error_label="validation_failed",
                fields=[
                    item.get("label") or item.get("id") or "field" for item in invalid_fields
                ],
            )
            return False, _proposal_validation_message(validation_errors, invalid_fields), {
                "job_url": job_url,
                "steps": steps,
                "error_label": "validation_failed",
                "ambiguous": False,
                "screenshot": screenshot,
                "validation_errors": validation_errors[:10],
                "invalid_fields": invalid_fields,
            }
        return False, "Отправка отклика на Upwork не подтверждена", {
            "job_url": job_url,
            "steps": steps,
            "error_label": "payload_receipt_unverified",
            "ambiguous": True,
            "screenshot": screenshot,
            "validation_errors": validation_errors[:10],
        }
    except Exception as exc:
        screenshot = await _save_debug_screenshot(page, "exception")
        return False, f"Ошибка отправки отклика на Upwork: {exc}", {
            "job_url": job_url,
            "steps": steps,
            "error_label": "submit_failed",
            "screenshot": screenshot,
            "exception_type": type(exc).__name__,
        }


async def read_upwork_connects_from_page(page: Page) -> int | None:
    """Read leftover Connects from the current page or the Connects history."""
    try:
        remaining = parse_upwork_connects_remaining(await page.inner_text("body") or "")
    except Exception as exc:
        logger.warning("Upwork connects read failed", error=type(exc).__name__)
        remaining = None
    if remaining is not None and "connects/history" in (page.url or ""):
        return remaining
    try:
        await page.goto(CONNECTS_HISTORY_URL, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(2500)
        remaining = parse_upwork_connects_remaining(await page.inner_text("body") or "")
    except Exception as exc:
        logger.warning("Upwork connects history read failed", error=type(exc).__name__)
        return remaining
    return remaining


async def attach_upwork_connects_to_debug(page: Page) -> dict[str, int]:
    remaining = await read_upwork_connects_from_page(page)
    if remaining is None:
        return {}
    save_upwork_connects_remaining(remaining)
    logger.info("Upwork connects remaining", connects_remaining=remaining)
    return upwork_connects_fields(remaining)


async def probe_upwork_connects_remaining() -> int | None:
    """Open Connects history in the saved session and cache the leftover balance."""
    settings = get_settings()
    playwright: Playwright | None = None
    browser: Browser | None = None
    try:
        playwright, browser, page = await launch_browser()
        if not await login(page, settings.upwork_email, settings.upwork_password):
            logger.warning("Upwork connects probe skipped, login failed")
            return None
        remaining = await read_upwork_connects_from_page(page)
        if remaining is not None:
            save_upwork_connects_remaining(remaining)
        return remaining
    except Exception as exc:
        logger.warning("Upwork connects probe failed", error=type(exc).__name__)
        return None
    finally:
        if playwright is not None and browser is not None:
            await close_browser(playwright, browser)


async def probe_upwork_proposal_presence(job_url: str) -> str:
    """Open the job page and report whether this account already sent a proposal."""
    settings = get_settings()
    playwright: Playwright | None = None
    browser: Browser | None = None
    try:
        playwright, browser, page = await launch_browser()
        if not await login(page, settings.upwork_email, settings.upwork_password):
            logger.warning("Upwork proposal presence probe skipped, login failed")
            return "unknown"
        await page.goto(job_url, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(2500)
        if _is_login_url(page.url) or await _is_blocked(page):
            return "unknown"
        return classify_upwork_proposal_presence(await page.inner_text("body") or "")
    except Exception as exc:
        logger.warning("Upwork proposal presence probe failed", error=type(exc).__name__)
        return "unknown"
    finally:
        if playwright is not None and browser is not None:
            await close_browser(playwright, browser)


async def send_upwork_offer(
    job_url: str,
    content: str,
) -> tuple[bool, str | None, dict[str, Any] | None]:
    settings = get_settings()
    async with _send_lock:
        candidates = upwork_browser_proxy_candidates(settings)
        last_result: tuple[bool, str | None, dict[str, Any] | None] = (
            False,
            "Не удалось войти в Upwork — проверьте сессию",
            None,
        )
        for proxy in candidates:
            label = mask_proxy(proxy) if proxy else "direct"
            playwright: Playwright | None = None
            browser: Browser | None = None
            try:
                playwright, browser, page = await launch_browser(proxy=proxy)
                if not await login(page, settings.upwork_email, settings.upwork_password):
                    last_result = (
                        False,
                        "Не удалось войти в Upwork — проверьте сессию",
                        {
                            "job_url": job_url,
                            "error_label": "login_failed",
                            "proxy": label,
                        },
                    )
                    continue
                success, error, debug = await _submit_proposal(page, job_url, content)
                debug = dict(debug or {})
                debug["platform"] = "upwork"
                debug["dry_run"] = False
                debug["proxy"] = label
                if success:
                    await _save_storage_state(page)
                return success, error, debug
            except Exception as exc:
                logger.error(
                    "Upwork offer send failed",
                    error=str(exc),
                    url=job_url,
                    proxy=label,
                    exc_type=type(exc).__name__,
                )
                last_result = (
                    False,
                    f"Ошибка отправки отклика на Upwork: {exc}",
                    {
                        "job_url": job_url,
                        "error_label": "submit_exception",
                        "proxy": label,
                        "exception_type": type(exc).__name__,
                    },
                )
            finally:
                if playwright is not None and browser is not None:
                    await close_browser(playwright, browser)
        return last_result

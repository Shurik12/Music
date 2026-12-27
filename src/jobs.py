"""Job monitor: collects vacancies from safe public sources.

Sources (all configurable via the ``jobs:`` section of ``config/config.yaml``):

* **Telegram** — public channel previews (``https://t.me/s/<channel>``);
* **RemoteOK** — public JSON feed (``https://remoteok.com/api``);
* **Greenhouse** — public job-board JSON per company
  (``https://boards-api.greenhouse.io/v1/boards/<board>/jobs``).

Vacancies are filtered by keyword regexes, deduplicated in
``private/jobs/seen.json`` and written to ``private/jobs/latest.md`` +
``private/jobs/latest.json`` (all gitignored). Lazy: no network calls and no
``requests`` import at import/construction time.
"""

import html as html_lib
import json
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from . import paths

logger = logging.getLogger(__name__)

DEFAULT_KEYWORDS = [
    "frontend", "front-end", "react", "reactjs", "typescript", "javascript",
    "team lead", "tech lead", "техлид", "технический лидер",
    "руководитель разработки", "product owner", "product manager",
    "продакт", "продакт-менеджер", "game producer", "продюсер",
    "геймдев", "gamedev", "game design", "game designer",
    "ai", "ии", "llm", "machine learning", "unity", "c#", ".net", "dotnet",
]
DEFAULT_TELEGRAM_CHANNELS = [
    "gamedevjobs", "gamedev_job", "game_dev_jobs", "product_jobs",
    "it_remote", "rabotav_it", "vakansii_it", "devjobs",
]
DEFAULT_GREENHOUSE_BOARDS = [
    "gitlab", "discord", "reddit", "figma", "dropbox", "riotgames",
    "epicgames",
]
REMOTEOK_URL = "https://remoteok.com/api"
GREENHOUSE_URL = "https://boards-api.greenhouse.io/v1/boards/{board}/jobs"
TELEGRAM_URL = "https://t.me/s/{channel}"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) MusicJobMonitor/1.0"


class JobMonitorError(RuntimeError):
    """Raised for job-monitor configuration/storage failures."""


def _as_list(value: Any, default: List[str]) -> List[str]:
    if value is None or value == "":
        return list(default)
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if isinstance(value, (list, tuple)):
        return [str(part).strip() for part in value if str(part).strip()]
    raise ValueError("jobs list setting must be a list or comma-separated string")


def _compile_keywords(keywords: Iterable[str]) -> List[Tuple[str, re.Pattern[str]]]:
    return [
        (kw, re.compile(rf"(?<!\w){re.escape(kw)}(?!\w)", re.IGNORECASE))
        for kw in keywords
    ]


def _first_keyword(text: str, patterns: List[Tuple[str, re.Pattern[str]]]) -> str:
    for kw, pattern in patterns:
        if pattern.search(text):
            return kw
    return ""


def _clean_html(raw: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", raw or "", flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html_lib.unescape(text).replace("\u00a0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def parse_telegram_posts(html: str) -> List[Dict[str, str]]:
    """Parse messages from a public ``t.me/s/<channel>`` preview page."""
    posts: List[Dict[str, str]] = []
    marks = [(m.start(), m.group(1)) for m in re.finditer(r'data-post="([^"]+)"', html)]
    for idx, (start, post_path) in enumerate(marks):
        end = marks[idx + 1][0] if idx + 1 < len(marks) else len(html)
        block = html[start:end]
        match = re.search(
            r'class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', block, re.S
        )
        if not match:
            continue
        text = _clean_html(match.group(1))
        if not text:
            continue
        time_match = re.search(r'<time[^>]*datetime="([^"]+)"', block)
        posts.append(
            {
                "post_path": post_path,
                "text": text,
                "published_at": time_match.group(1) if time_match else "",
            }
        )
    return posts


class JobMonitor:
    """Collects vacancies from Telegram, RemoteOK and Greenhouse into a digest."""

    def __init__(
        self,
        config: Optional[Dict[str, Any]] = None,
        config_path: Optional[Path] = None,
        proxy: Optional[str] = None,
        jobs_dir: Optional[Path] = None,
    ):
        config = dict(config or {})
        self.config = config
        self.config_path = Path(config_path) if config_path else paths.DEFAULT_CONFIG_FILE
        self.proxy = proxy or None
        self.keywords = _as_list(config.get("keywords"), DEFAULT_KEYWORDS)
        self.telegram_channels = _as_list(
            config.get("telegram_channels"), DEFAULT_TELEGRAM_CHANNELS
        )
        self.greenhouse_boards = _as_list(
            config.get("greenhouse_boards"), DEFAULT_GREENHOUSE_BOARDS
        )
        self.use_telegram = bool(config.get("telegram", True))
        self.use_remoteok = bool(config.get("remoteok", True))
        self.use_greenhouse = bool(config.get("greenhouse", True))
        self.timeout = float(config.get("timeout") or 20)
        self.limit_per_source = int(config.get("limit_per_source") or 30)
        self.limit_per_channel = int(config.get("limit_per_channel") or 10)
        self.jobs_dir = (
            paths.resolve(jobs_dir) if jobs_dir else paths.JOBS_DIR
        )
        self.seen_path = self.jobs_dir / "seen.json"
        self.digest_path = self.jobs_dir / "latest.md"
        self.latest_json_path = self.jobs_dir / "latest.json"

    # ===== Status =====

    def settings(self) -> Dict[str, Any]:
        """Return the effective monitor settings (no network calls)."""
        return {
            "keywords": list(self.keywords),
            "telegram": self.use_telegram,
            "telegram_channels": list(self.telegram_channels),
            "remoteok": self.use_remoteok,
            "greenhouse": self.use_greenhouse,
            "greenhouse_boards": list(self.greenhouse_boards),
            "limit_per_source": self.limit_per_source,
            "limit_per_channel": self.limit_per_channel,
            "timeout": self.timeout,
            "jobs_dir": str(self.jobs_dir),
            "seen_file": str(self.seen_path),
            "digest_file": str(self.digest_path),
            "proxy": self.proxy,
        }

    # ===== HTTP =====

    def _session(self) -> Any:
        import requests

        session = requests.Session()
        session.trust_env = False
        session.headers.update({"User-Agent": USER_AGENT})
        if self.proxy:
            session.proxies = {"http": self.proxy, "https": self.proxy}
        return session

    # ===== Storage =====

    def _load_seen(self) -> Dict[str, Any]:
        if not self.seen_path.exists():
            return {}
        try:
            data = json.loads(self.seen_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            raise JobMonitorError(f"Cannot read {self.seen_path}: {e}") from e
        return data if isinstance(data, dict) else {}

    def _save_seen(self, seen: Dict[str, Any]) -> None:
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.seen_path.with_name(self.seen_path.name + ".tmp")
        tmp.write_text(
            json.dumps(seen, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        tmp.replace(self.seen_path)

    # ===== Collectors =====

    @staticmethod
    def _vacancy(
        source: str,
        native_id: str,
        title: str,
        url: str,
        **fields: Any,
    ) -> Dict[str, Any]:
        vacancy = {
            "source": source,
            "id": str(native_id),
            "title": (title or "").strip(),
            "company": fields.get("company", ""),
            "url": url,
            "location": fields.get("location", ""),
            "salary": fields.get("salary", ""),
            "published_at": fields.get("published_at", ""),
            "matched": fields.get("matched", ""),
            "description": fields.get("description", ""),
        }
        return vacancy

    def collect_telegram(
        self, session: Any, patterns: List[Tuple[str, re.Pattern[str]]]
    ) -> List[Dict[str, Any]]:
        vacancies: List[Dict[str, Any]] = []
        for channel in self.telegram_channels:
            name = channel.lstrip("@")
            response = session.get(
                TELEGRAM_URL.format(channel=name), timeout=self.timeout
            )
            response.raise_for_status()
            channel_items: List[Dict[str, Any]] = []
            for post in parse_telegram_posts(response.text):
                kw = _first_keyword(post["text"], patterns)
                if not kw:
                    continue
                first_line = post["text"].splitlines()[0].strip()
                title = re.sub(r"[*_`#]+", "", first_line)[:140]
                channel_items.append(
                    self._vacancy(
                        "telegram",
                        post["post_path"],
                        title or f"Post {post['post_path']}",
                        f"https://t.me/{post['post_path']}",
                        company=f"@{name}",
                        published_at=post["published_at"],
                        matched=kw,
                        description=post["text"],
                    )
                )
            vacancies.extend(channel_items[: self.limit_per_channel])
        return vacancies

    def collect_remoteok(
        self, session: Any, patterns: List[Tuple[str, re.Pattern[str]]]
    ) -> List[Dict[str, Any]]:
        response = session.get(REMOTEOK_URL, timeout=self.timeout)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, list):
            raise JobMonitorError("Unexpected RemoteOK response")
        vacancies: List[Dict[str, Any]] = []
        for item in data:
            if not isinstance(item, dict) or not item.get("position"):
                continue  # first item is the legal notice
            title = str(item.get("position") or "")
            tags = [str(t) for t in (item.get("tags") or [])]
            kw = _first_keyword(" ".join([title, " ".join(tags)]), patterns)
            if not kw:
                continue
            salary = ""
            smin, smax = item.get("salary_min"), item.get("salary_max")
            if smin or smax:
                salary = f"${smin or 0:,} - ${smax or 0:,}"
            slug = item.get("slug") or ""
            url = item.get("url") or (
                f"https://remoteok.com/remote-jobs/{slug}" if slug else ""
            )
            vacancies.append(
                self._vacancy(
                    "remoteok",
                    item.get("id") or slug,
                    title,
                    url,
                    company=item.get("company", ""),
                    location=item.get("location", ""),
                    salary=salary,
                    published_at=item.get("date", ""),
                    matched=kw,
                    description=_clean_html(str(item.get("description") or "")),
                )
            )
        vacancies.sort(key=lambda v: v.get("published_at") or "", reverse=True)
        return vacancies[: self.limit_per_source]

    def collect_greenhouse(
        self, session: Any, patterns: List[Tuple[str, re.Pattern[str]]]
    ) -> List[Dict[str, Any]]:
        vacancies: List[Dict[str, Any]] = []
        for board in self.greenhouse_boards:
            response = session.get(
                GREENHOUSE_URL.format(board=board), timeout=self.timeout
            )
            response.raise_for_status()
            data = response.json()
            for job in data.get("jobs") or []:
                if not isinstance(job, dict):
                    continue
                title = str(job.get("title") or "")
                kw = _first_keyword(title, patterns)
                if not kw:
                    continue
                location = (job.get("location") or {}).get("name") or ""
                vacancies.append(
                    self._vacancy(
                        "greenhouse",
                        job.get("id") or job.get("absolute_url") or title,
                        title,
                        job.get("absolute_url") or "",
                        company=data.get("company_name") or board,
                        location=location,
                        published_at=job.get("updated_at") or "",
                        matched=kw,
                    )
                )
        vacancies.sort(key=lambda v: v.get("published_at") or "", reverse=True)
        return vacancies[: self.limit_per_source]

    # ===== Scan / digest =====

    def _render_digest(
        self,
        new_items: List[Dict[str, Any]],
        counts: Dict[str, int],
        errors: List[Tuple[str, str]],
        stamp: str,
    ) -> str:
        lines = [f"# Job Monitor digest — {stamp}", ""]
        counts_text = ", ".join(f"{name}: {n}" for name, n in counts.items())
        lines.append(f"New vacancies: **{len(new_items)}** ({counts_text})")
        lines.append("")
        if not new_items:
            lines.append("_No new vacancies._")
            lines.append("")
        for idx, item in enumerate(new_items, 1):
            lines.append(f"## {idx}. {item['title']} — {item['company']}")
            meta = []
            if item.get("location"):
                meta.append(f"Location: {item['location']}")
            if item.get("salary"):
                meta.append(f"Salary: {item['salary']}")
            if item.get("published_at"):
                meta.append(f"Published: {item['published_at']}")
            if item.get("matched"):
                meta.append(f"Matched: `{item['matched']}`")
            for line in meta:
                lines.append(f"- {line}")
            if item.get("url"):
                lines.append(f"- URL: {item['url']}")
            snippet = " ".join((item.get("description") or "").split())
            if snippet:
                lines.append("")
                lines.append(f"> {snippet[:400]}{'…' if len(snippet) > 400 else ''}")
            lines.append("")
        if errors:
            lines.append("## Errors")
            for name, message in errors:
                lines.append(f"- **{name}**: {message}")
            lines.append("")
        return "\n".join(lines)

    def scan(self) -> Dict[str, Any]:
        """Run all enabled collectors, store new vacancies and write the digest."""
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        patterns = _compile_keywords(self.keywords)
        seen = self._load_seen()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        new_items: List[Dict[str, Any]] = []
        counts: Dict[str, int] = {}
        errors: List[Tuple[str, str]] = []

        collectors: List[Tuple[str, Any]] = []
        if self.use_telegram:
            collectors.append(("telegram", self.collect_telegram))
        if self.use_remoteok:
            collectors.append(("remoteok", self.collect_remoteok))
        if self.use_greenhouse:
            collectors.append(("greenhouse", self.collect_greenhouse))

        with self._session() as session:
            for name, collector in collectors:
                try:
                    items = collector(session, patterns)
                except Exception as e:
                    logger.warning("Job source %s failed: %s", name, e)
                    errors.append((name, str(e)))
                    counts[name] = 0
                    continue
                fresh: List[Dict[str, Any]] = []
                for item in items:
                    key = f"{item['source']}:{item['id']}"
                    if key in seen:
                        continue
                    seen[key] = {
                        "title": item["title"],
                        "url": item["url"],
                        "first_seen": now,
                    }
                    fresh.append(item)
                counts[name] = len(fresh)
                new_items.extend(fresh)

        self._save_seen(seen)
        digest = self._render_digest(new_items, counts, errors, stamp)
        tmp = self.digest_path.with_name(self.digest_path.name + ".tmp")
        tmp.write_text(digest, encoding="utf-8")
        tmp.replace(self.digest_path)
        latest_tmp = self.latest_json_path.with_name(
            self.latest_json_path.name + ".tmp"
        )
        latest_tmp.write_text(
            json.dumps(new_items, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        latest_tmp.replace(self.latest_json_path)
        logger.info(
            "Job scan finished: %d new (%s), errors: %d",
            len(new_items), counts, len(errors),
        )
        return {
            "new": new_items,
            "counts": counts,
            "errors": errors,
            "digest_path": str(self.digest_path),
            "latest_json_path": str(self.latest_json_path),
        }

"""A minimal GitHub REST client: read one issue, open one pull request.

Standard library only, and imports nothing from AutoCode. The token comes from
GITHUB_TOKEN or GH_TOKEN; reading a public issue works without one. `signed_in()` also
takes the GitHub CLI's own sign-in (`gh auth token`) when neither is set. Set
AUTOCODE_GITHUB_API for GitHub Enterprise (https://HOST/api/v3).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

try:
    from . import autocode_util as util
except ImportError:
    import autocode_util as util

API = "https://api.github.com"
_URL = re.compile(r"https?://[^/]+/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+)/(?:issues|pull)/(?P<number>\d+)/?(?:[?#].*)?$")
_SHORT = re.compile(r"(?:(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+)#|#)?(?P<number>\d+)$")
_REMOTE = re.compile(r"(?:[:/])(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+?)(?:\.git)?/?$")
_COMMIT = re.compile(r"(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+)@(?P<commit>[0-9a-f]{40})$")


class GitHubError(RuntimeError):
    """The issue reference is invalid, or GitHub refused a request."""


@dataclass(frozen=True)
class IssueRef:
    owner: str
    repo: str
    number: int

    def __str__(self) -> str:
        return f"{self.owner}/{self.repo}#{self.number}"

    @property
    def slug(self) -> str:
        return f"{self.owner}-{self.repo}-{self.number}".lower()


@dataclass(frozen=True)
class CommitRef:
    """An upstream commit that made a change no issue or pull request describes: OWNER/REPO@SHA.

    A benchmark case taken from such a commit (Arena) cites it as its source. It names where the change
    came from; the task brief shows only the repository, so the fix's own commit is not handed to the run.
    """

    owner: str
    repo: str
    commit: str

    def __str__(self) -> str:
        return f"{self.owner}/{self.repo}@{self.commit}"


def parse_commit_ref(text: str) -> CommitRef | None:
    """``OWNER/REPO@FULL_SHA`` as a CommitRef, or None for any other text (an issue reference, say)."""
    match = _COMMIT.match(text.strip())
    return CommitRef(match.group("owner"), match.group("repo"), match.group("commit")) if match else None


def parse_ref(text: str, default_repo: tuple[str, str] | None = None) -> IssueRef:
    """Accept an issue URL, OWNER/REPO#N, or #N / N (with default_repo)."""
    text = text.strip()
    match = _URL.match(text) or _SHORT.match(text)
    if not match:
        raise GitHubError(f"not an issue reference: {text!r} (use a URL, OWNER/REPO#N or #N)")
    owner, repo = match.group("owner"), match.group("repo")
    if not owner:
        if not default_repo:
            raise GitHubError(f"{text!r} names no repository, and the project has no GitHub remote to infer it from")
        owner, repo = default_repo
    return IssueRef(owner, repo, int(match.group("number")))


def web_authority(api: str) -> tuple[str, int]:
    """The HTTPS web authority represented by a GitHub API configuration."""
    try:
        server = urlsplit(api)
        port = 443 if server.port is None else server.port
    except ValueError as error:
        raise GitHubError("invalid GitHub API authority") from error
    fixture = server.hostname in {"127.0.0.1", "localhost", "::1"}
    if (
        not server.hostname
        or server.username
        or server.password
        or (server.scheme != "https" and not (fixture and server.scheme == "http"))
    ):
        raise GitHubError("GitHub API must be HTTPS (HTTP is allowed only for explicit loopback fixtures)")
    return ("github.com", 443) if server.hostname == "api.github.com" or fixture else (server.hostname, port)


def parse_pull_request_url(text: str, *, api: str = API) -> IssueRef:
    """Bind an HTTPS PR web authority to the configured GitHub/Enterprise API.

    An explicitly configured loopback recorded API accepts github.com/443 only.
    Benign query/fragment anchors do not change the repository or head binding.
    """
    expected_host, expected_port = web_authority(api)
    try:
        value = urlsplit(text.strip())
        port = 443 if value.port is None else value.port
    except ValueError as error:
        raise GitHubError("invalid pull request authority") from error
    match = re.fullmatch(r"/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+)/pull/(?P<number>[1-9]\d*)/?", value.path)
    expected = f"https://{expected_host}{'' if expected_port == 443 else f':{expected_port}'}/OWNER/REPO/pull/N"
    if value.scheme != "https" or not value.hostname or value.username or value.password or not match:
        # A number, OWNER/REPO#N or an issue link: name the form, and the value unless it carries a credential.
        given = "" if value.username or value.password or len(text) > 200 else f", not {text.strip()!r}"
        raise GitHubError(f"pull request URL must be {expected}{given}")
    if value.hostname != expected_host or port != expected_port:
        raise GitHubError(f"pull request URL must match the configured GitHub API web host and port: {expected}")
    return IssueRef(match["owner"], match["repo"], int(match["number"]))


def repo_from_remote(url: str) -> tuple[str, str] | None:
    """OWNER, REPO from a git remote URL (https or ssh), or None."""
    match = _REMOTE.search(url.strip())
    return (match.group("owner"), match.group("repo")) if match else None


Transport = Callable[[str, str, dict, bytes | None], tuple[int, object]]


def _urllib(method: str, url: str, headers: dict, body: bytes | None) -> tuple[int, object]:
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read() or b"null")
        except ValueError:
            return error.code, None
    except urllib.error.URLError as error:
        raise GitHubError(f"{method} {url}: {error.reason}") from None


class Client:
    def __init__(self, token: str | None = None, api: str | None = None, transport: Transport = _urllib):
        self.token = token if token is not None else (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"))
        self.api = (api or os.environ.get("AUTOCODE_GITHUB_API") or API).rstrip("/")
        self.transport = transport

    def pulls_for_branch(self, owner: str, repo: str, *, head: str, base: str) -> list[dict]:
        query = urlencode({"state": "all", "head": f"{owner}:{head}", "base": base, "per_page": 100})
        result = self._call("GET", f"/repos/{owner}/{repo}/pulls?{query}")
        if not isinstance(result, list) or len(result) >= 100 or any(not isinstance(row, dict) for row in result):
            raise GitHubError("Cannot reconcile pull-request identity for this branch")
        return result

    def open_pulls_for_head(self, owner: str, repo: str, *, head: str) -> list[dict]:
        """Open pull requests from ``owner:head`` (at most 10), used to identify ``review this PR``."""
        query = urlencode({"state": "open", "head": f"{owner}:{head}", "per_page": 10})
        result = self._call("GET", f"/repos/{owner}/{repo}/pulls?{query}")
        if not isinstance(result, list) or any(not isinstance(row, dict) for row in result):
            raise GitHubError("Cannot inspect open pull requests for this branch")
        return result

    def repository(self, owner: str, repo: str) -> dict:
        result = self._call("GET", f"/repos/{owner}/{repo}")
        if not isinstance(result, dict):
            raise GitHubError("Cannot inspect repository access")
        return result

    def update_pull_body(self, owner: str, repo: str, number: int, body: str) -> dict:
        if not self.token:
            raise GitHubError("updating a pull request needs GITHUB_TOKEN or GH_TOKEN")
        return self._call("PATCH", f"/repos/{owner}/{repo}/pulls/{number}", {"body": util.redact(body)})

    def issue(self, ref: IssueRef, max_comments: int = 30) -> dict:
        """The issue with up to max_comments of its most recent comments under "comments_list"."""
        issue = self._call("GET", f"/repos/{ref.owner}/{ref.repo}/issues/{ref.number}")
        if "pull_request" in issue:
            raise GitHubError(f"{ref} is a pull request, not an issue")
        comments = self._newest_comments(ref, issue.get("comments"), max_comments) if issue.get("comments") else []
        return {**issue, "comments_list": comments}

    def _newest_comments(self, ref: IssueRef, total: object, max_comments: int) -> list:
        """The newest max_comments comments, oldest first, read from the last page backwards.

        GitHub lists comments oldest first, so the newest are on the last page, and that page is
        short whenever the total is not a multiple of the page size: the 31st comment is alone on
        the second page of 30. Reading only that page hid the comments just before the boundary,
        so the pages before it are read until the newest max_comments are in hand.
        """
        if not max_comments:
            return []
        per_page = min(max_comments, 100)
        count = total if isinstance(total, int) else 0  # GitHub's count; anything else reads the first page
        page = max(1, -(-count // per_page))
        comments: list = []
        while page >= 1 and len(comments) < max_comments:
            rows = self._call(
                "GET", f"/repos/{ref.owner}/{ref.repo}/issues/{ref.number}/comments?per_page={per_page}&page={page}"
            )
            if isinstance(rows, list):
                comments = rows + comments
            page -= 1
        return comments[-max_comments:]

    def open_issues(self, owner: str, repo: str, label: str | None) -> list[dict]:
        """Open, non-PR issues carrying one label (any label when None), newest first: at most 100."""
        query = urlencode({**({"labels": label} if label else {}), "state": "open", "per_page": 100})
        rows = self._call("GET", f"/repos/{owner}/{repo}/issues?{query}")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise GitHubError("GitHub returned an invalid issue list")
        return [row for row in rows if "pull_request" not in row]

    def label_actor(self, ref: IssueRef, label: str, max_pages: int = 10) -> str | None:
        """The login that most recently applied ``label`` to the issue, from its event history.

        GitHub authenticated whoever applied the label, so this names the person who asked for the
        work, unlike the issue's author or a Git identity. Events are listed oldest first; at most
        ``max_pages`` pages of 100 are read, and None means no such event was found in them.
        """
        actor = None
        for page in range(1, max_pages + 1):
            rows = self._call(
                "GET", f"/repos/{ref.owner}/{ref.repo}/issues/{ref.number}/events?per_page=100&page={page}"
            )
            if not isinstance(rows, list):
                raise GitHubError("GitHub returned an invalid issue event list")
            for row in rows:
                if not isinstance(row, dict) or row.get("event") != "labeled":
                    continue
                if (row.get("label") or {}).get("name") == label:
                    actor = (row.get("actor") or {}).get("login") or actor
            if len(rows) < 100:
                break
        return actor

    def issue_comment(self, ref: IssueRef, body: str) -> dict:
        """Post one comment on an issue; reading needs no token, posting does."""
        if not self.token:
            raise GitHubError("posting an issue comment needs GITHUB_TOKEN or GH_TOKEN")
        return self._call(
            "POST", f"/repos/{ref.owner}/{ref.repo}/issues/{ref.number}/comments", {"body": util.redact(body)}
        )

    def pull_request(self, ref: IssueRef) -> dict:
        """Read the current pull request, including its exact head and base commits."""
        result = self._call("GET", f"/repos/{ref.owner}/{ref.repo}/pulls/{ref.number}")
        if not isinstance(result, dict):
            raise GitHubError("GitHub returned an invalid pull request")
        return result

    def pull_request_with_comments(
        self,
        ref: IssueRef,
        max_comments: int = 30,
        *,
        include_reviews: bool = False,
    ) -> dict:
        """Read a pull request with up to max_comments of its recent conversation (and optional review) comments."""
        pull = self.pull_request(ref)
        comments_list = self._newest_comments(ref, pull.get("comments"), max_comments)
        if not include_reviews:
            return {**pull, "comments_list": comments_list}
        per_page = min(max(max_comments, 1), 100) if max_comments else 0
        reviews_list: list[dict] = []
        review_comments_list: list[dict] = []
        if per_page:
            try:
                rows = self._call(
                    "GET",
                    f"/repos/{ref.owner}/{ref.repo}/pulls/{ref.number}/reviews?per_page={per_page}&page=1",
                )
                if isinstance(rows, list):
                    reviews_list = [row for row in rows if isinstance(row, dict)][-max_comments:]
            except GitHubError:
                reviews_list = []
            rc_total = pull.get("review_comments")
            if isinstance(rc_total, int) and rc_total > 0:
                try:
                    rows = self._call(
                        "GET",
                        f"/repos/{ref.owner}/{ref.repo}/pulls/{ref.number}/comments?per_page={per_page}&page=1",
                    )
                    if isinstance(rows, list):
                        review_comments_list = [row for row in rows if isinstance(row, dict)][-max_comments:]
                except GitHubError:
                    review_comments_list = []
        return {
            **pull,
            "comments_list": comments_list,
            "reviews_list": reviews_list,
            "review_comments_list": review_comments_list,
        }

    def pull_request_files(self, ref: IssueRef) -> list[dict]:
        """Every changed file, including GitHub's new-side patch anchors."""
        files = []
        for page in range(1, 31):
            result = self._call(
                "GET", f"/repos/{ref.owner}/{ref.repo}/pulls/{ref.number}/files?per_page=100&page={page}"
            )
            if not isinstance(result, list) or any(not isinstance(row, dict) for row in result):
                raise GitHubError("GitHub returned an invalid pull request file list")
            files.extend(result)
            if len(result) < 100:
                return files
        raise GitHubError("Pull request file listing exceeds GitHub's 3,000-file limit")

    def comment_review(self, ref: IssueRef, *, commit_id: str, body: str, comments: list[dict]) -> dict:
        """Submit COMMENT only; this method cannot approve or request changes."""
        if not self.token:
            raise GitHubError("posting a review needs GITHUB_TOKEN or GH_TOKEN")
        return self._call(
            "POST",
            f"/repos/{ref.owner}/{ref.repo}/pulls/{ref.number}/reviews",
            {
                "event": "COMMENT",
                "commit_id": commit_id,
                "body": util.redact(body),
                "comments": [{**row, "body": util.redact(row["body"])} for row in comments],
            },
        )

    def open_pull_request(
        self, owner: str, repo: str, *, head: str, base: str, title: str, body: str, draft: bool = True
    ) -> dict:
        if not self.token:
            raise GitHubError("opening a pull request needs GITHUB_TOKEN or GH_TOKEN")
        # Credentials must not leave the run (#712). The raw report in the run
        # directory is untouched; only this export is redacted.
        return self._call(
            "POST",
            f"/repos/{owner}/{repo}/pulls",
            {"head": head, "base": base, "title": title, "body": util.redact(body), "draft": draft},
        )

    def _call(self, method: str, path: str, payload: dict | None = None):
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "autocode-issue",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode()
        status, data = self.transport(method, self.api + path, headers, body)
        if not 200 <= status < 300:
            message = data.get("message") if isinstance(data, dict) else None
            detail = (
                "; ".join(str(e.get("message", e)) for e in data.get("errors", [])) if isinstance(data, dict) else ""
            )
            raise GitHubError(
                f"{method} {path} returned {status}: {message or 'no message'}" + (f" ({detail})" if detail else "")
            )
        return data


def signed_in(api: str | None = None, transport: Transport = _urllib) -> Client:
    """A client with GITHUB_TOKEN or GH_TOKEN, else the GitHub CLI's sign-in for the API's host.

    A person who signed in with `gh auth login` and set no token reads their private issues too. A
    loopback fixture API never asks the GitHub CLI, so tests see only the token they set.
    """
    client = Client(api=api, transport=transport)
    if client.token or not shutil.which("gh"):
        return client
    try:
        if urlsplit(client.api).hostname in {"127.0.0.1", "localhost", "::1"}:
            return client
        host, _ = web_authority(client.api)
        reply = subprocess.run(
            ["gh", "auth", "token", "--hostname", host],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError, ValueError, GitHubError):
        return client
    if reply.returncode == 0:
        client.token = reply.stdout.strip() or None
    return client

"""Encode a workspace selector as inert text for Windows toast activation."""
import base64
import binascii
import re


def focus_uri(protocol, workspace):
    base = protocol + "://focus"
    if not workspace:
        return base
    encoded = base64.urlsafe_b64encode(workspace.encode("utf-8")).decode("ascii").rstrip("=")
    return base + "/" + encoded


def focus_selector(protocol, uri):
    base = protocol + "://focus"
    if uri == base:
        return ""
    match = re.fullmatch(re.escape(base) + r"/([A-Za-z0-9_-]{1,1100})/?", uri or "")
    if not match:
        raise ValueError("Invalid focus URI")
    value = match.group(1)
    try:
        selector = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True).decode("utf-8")
    except (UnicodeError, binascii.Error) as error:
        raise ValueError("Invalid focus selector") from error
    if not selector or len(selector) > 200 or not selector.isprintable():
        raise ValueError("Invalid focus selector")
    return selector


def matching_window(windows, selector):
    """Only accept a unique matching title. An empty selector requires one window."""
    needle = selector.casefold()
    if needle.startswith("workspace:"):
        name = needle[len("workspace:"):]
        matches = []
        for handle, title in windows:
            parts = title.casefold().split(" - ")
            if parts[-1] in {"visual studio code", "visual studio code - insiders"}:
                parts.pop()
            workspace = parts[-1].strip() if parts else ""
            # VS Code appends a localized Workspace marker to named workspaces.
            workspace = re.sub(r"(?:\s+(?:\((?:工作区|workspace)\)|\[ssh:[^\]]+\]))+$",
                               "", workspace)
            if name and workspace == name:
                matches.append(handle)
    else:
        matches = [handle for handle, title in windows if needle in title.casefold()]
    return matches[0] if len(matches) == 1 else None


def codex_thread_uri(thread_id):
    """Construct only a link to a specific Codex thread."""
    if not isinstance(thread_id, str) or not re.fullmatch(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", thread_id
    ):
        raise ValueError("Invalid Codex thread ID")
    return "codex://threads/" + thread_id

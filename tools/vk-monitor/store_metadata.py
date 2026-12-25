"""Sanitized optional storefront metadata and regional catalog observations."""
import hashlib
import json
import re
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import urlsplit, parse_qs

VERSION = re.compile(r"[0-9][0-9A-Za-z._+-]{0,63}\Z")
HASH = re.compile(r"[a-f0-9]{64}\Z")
FIELDS = {"version_code", "size_bytes", "min_sdk", "target_sdk", "updated_date",
          "min_os", "developer_sha256", "release_notes_sha256"}
CATALOG_UNRESOLVED_CODES = ("9901", "9904")
CATALOG_UNRESOLVED_PREFIX = "store-catalog-unresolved-"


def unresolved_code(snapshot):
    if isinstance(snapshot, dict) and snapshot.get("listing") == "unresolved" and snapshot.get("catalog_error") in CATALOG_UNRESOLVED_CODES:
        return snapshot["catalog_error"]
    return None


GALAXY_REASONS = {"9901": "ambiguous-status", "9904": "country-or-mcc-unsupported"}


def catalog_failure(snapshot):
    code = snapshot["catalog_error"]
    suffix = "-" + snapshot["catalog_reason"] if "catalog_reason" in snapshot else ""
    if snapshot.get("catalog_repeated"):
        suffix += "-repeated"
    return CATALOG_UNRESOLVED_PREFIX + code + suffix


def catalog_reason(failure):
    for code, reason in GALAXY_REASONS.items():
        key = CATALOG_UNRESOLVED_PREFIX + code + "-" + reason
        if failure in (key, key + "-repeated"):
            return reason
    return ""


def unresolved_failure_code(reason):
    if isinstance(reason, str) and reason.startswith(CATALOG_UNRESOLVED_PREFIX):
        code = reason[len(CATALOG_UNRESOLVED_PREFIX):]
        if catalog_reason(reason):
            return code.partition("-")[0]
        return code if code in CATALOG_UNRESOLVED_CODES else None
    return None


def text_hash(value):
    if isinstance(value, str) and value.strip() and len(value) <= 100000:
        return hashlib.sha256(" ".join(value.split()).encode()).hexdigest()
    return None


def number(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,15}", value):
        value = int(value)
    return value if type(value) is int and 0 < value < 2**53 else None


def date(value):
    if not isinstance(value, str):
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:T[0-9:.+-]+Z?)?", value):
        try:
            return datetime.strptime(value[:10], "%Y-%m-%d").date().isoformat()
        except ValueError:
            return None
    for fmt in ("%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(value.strip(), fmt).date().isoformat()
        except ValueError:
            pass
    return None


def optional(item, mapping):
    result = {}
    for key, field in mapping.items():
        value = item.get(field)
        if key in {"version_code", "size_bytes", "min_sdk", "target_sdk"}:
            value = number(value)
            if key.endswith("_sdk") and value is not None and value > 1000:
                value = None
        elif key == "updated_date":
            value = date(value)
        elif key == "min_os":
            value = value if isinstance(value, str) and VERSION.fullmatch(value) else None
        else:
            value = text_hash(value)
        if value is not None:
            result[key] = value
    return result


RUSTORE = {"version_code":"versionCode", "size_bytes":"fileSize",
           "min_sdk":"minSdkVersion", "target_sdk":"targetSdkVersion",
           "updated_date":"appVerUpdatedAt", "developer_sha256":"companyName",
           "release_notes_sha256":"whatsNew"}
# These are optional storefront fields, not promises of API coverage.
HUAWEI = {"version_code":"versionCode", "size_bytes":"size", "updated_date":"releaseDate",
          "developer_sha256":"developerName", "release_notes_sha256":"newFeatures"}
SAMSUNG = {"version_code":"contentBinaryVersionCode", "size_bytes":"contentBinarySize",
           "updated_date":"contentUpdateDate", "developer_sha256":"sellerName",
           "release_notes_sha256":"contentNewFeatures"}
APPLE = {"size_bytes":"fileSizeBytes", "updated_date":"currentVersionReleaseDate",
         "min_os":"minimumOsVersion", "developer_sha256":"sellerName",
         "release_notes_sha256":"releaseNotes"}
XIAOMI = {"version_code":"versionCode", "size_bytes":"apkSize",
          "developer_sha256":"developerName", "release_notes_sha256":"changeLog"}


def valid_appgallery(info):
    flags = {"btnDisable", "nonAdaptType"}
    return (isinstance(info, dict) and set(info) <= flags | {"country_echo"}
            and isinstance(info.get("country_echo"), str)
            and bool(re.fullmatch("(?:[A-Z]{2})?", info["country_echo"]))
            and all(type(info[k]) is int and 0 <= info[k] <= 99 for k in flags & info.keys()))


def valid_snapshot(value, catalog=False):
    if not isinstance(value, dict):
        return False
    if catalog:
        if value.get("listing") == "unresolved":
            return (set(value) - {"catalog_reason", "catalog_repeated"} == {"listing", "catalog_error", "catalog_message_sha256"}
                    and ("catalog_repeated" not in value or (value["catalog_repeated"] is True and "catalog_reason" in value))
                    and ("catalog_reason" not in value or (isinstance(value["catalog_error"], str)
                         and value["catalog_reason"] == GALAXY_REASONS.get(value["catalog_error"])))
                    and value["catalog_error"] in CATALOG_UNRESOLVED_CODES
                    and isinstance(value["catalog_message_sha256"], str)
                    and bool(HASH.fullmatch(value["catalog_message_sha256"])))
        if value.get("listing") == "not-listed":
            return set(value) == {"listing"}
        if value.get("listing") != "listed":
            return False
    elif "listing" in value or "version" not in value:
        return False
    if "appgallery" in value and (
            not catalog or "version" not in value or not valid_appgallery(value["appgallery"])):
        return False
    if set(value) - (FIELDS | {"version", "listing", "appgallery"}):
        return False
    if "version" in value and (not isinstance(value["version"], str) or not VERSION.fullmatch(value["version"])):
        return False
    for key in FIELDS & value.keys():
        v = value[key]
        if key in {"version_code", "size_bytes", "min_sdk", "target_sdk"}:
            if type(v) is not int or number(v) is None or (key.endswith("_sdk") and v > 1000):
                return False
        elif key == "updated_date":
            if date(v) != v or not isinstance(v, str):
                return False
        elif key == "min_os":
            if not isinstance(v, str) or not VERSION.fullmatch(v):
                return False
        elif not isinstance(v, str) or not HASH.fullmatch(v):
            return False
    return True


def comparable(previous, observed):
    # Missing optional fields are not evidence of changes. Newly exposed fields
    # are baselined, never inferred from an earlier release.
    if previous.get("version") != observed.get("version") or previous.get("listing") != observed.get("listing"):
        return dict(previous), dict(observed)
    old = dict(previous)
    new = dict(observed)
    for k in FIELDS:
        if k not in new and k in old:
            new[k] = old[k]
        elif k in new and k not in old:
            old[k] = new[k]
    return old, new


def describe(old, new):
    if old.get("listing") == "unresolved" or new.get("listing") == "unresolved":
        raise ValueError("Unresolved catalog observations are not app changes")
    if old.get("listing") != new.get("listing"):
        return ("APP_LISTING_RETURNED" if new.get("listing") == "listed" else "APP_NOT_LISTED") + "\nRegion-specific catalog observation; not proof of global removal."
    a, b = old.get("version_code"), new.get("version_code")
    if a is not None and b is not None and a != b:
        category = "APP_ROLLBACK" if b < a else ("APP_BUILD_CHANGED" if old.get("version") == new.get("version") else "APP_UPDATE")
    elif old.get("version") != new.get("version"):
        category = "APP_VERSION_CHANGED"
    else:
        category = "APP_METADATA_CHANGED"
    lines = [category]
    if "version" in old or "version" in new:
        lines += ["Previous version: " + str(old.get("version", "unknown")),
                  "Observed version: " + str(new.get("version", "unknown"))]
    for key in sorted(FIELDS):
        if key in old and key in new and old[key] != new[key]:
            lines.append(key + ": " + str(old[key]) + " -> " + str(new[key]))
    return "\n".join(lines)


def apple_lookup(body, app_id):
    data = json.loads(body)
    items = data["results"]
    if not isinstance(items, list) or type(data["resultCount"]) is not int or data["resultCount"] != len(items):
        raise ValueError("invalid lookup")
    if not items:
        return {"listing":"not-listed"}
    if len(items) != 1 or items[0].get("trackId") != app_id or items[0].get("wrapperType") != "software":
        raise ValueError("wrong app")
    item = items[0]
    value = item.get("version")
    if not isinstance(value, str) or not VERSION.fullmatch(value):
        raise ValueError("missing version")
    return {"listing":"listed", "version":value, **optional(item, APPLE)}


class PlayPage(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.urls = []
        self.parts = []
        self.hidden = 0
        self.title = False
        self.title_parts = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "link" and "canonical" in (attrs.get("rel") or "").lower().split():
            self.urls.append(attrs.get("href") or "")
        if tag == "meta" and attrs.get("property") == "og:url":
            self.urls.append(attrs.get("content") or "")
        if tag in {"script","style","noscript","svg","template"}:
            self.hidden += 1
        if tag == "title":
            self.title = True

    def handle_endtag(self, tag):
        if tag in {"script","style","noscript","svg","template"}:
            self.hidden = max(0, self.hidden - 1)
        if tag == "title":
            self.title = False

    def handle_data(self, value):
        if not self.hidden and value.strip():
            self.parts.append(value.strip())
            if self.title:
                self.title_parts.append(value.strip())


def play_listing(body, package):
    page = PlayPage()
    page.feed(body.decode("utf-8", errors="replace"))
    def identity(url):
        u = urlsplit(url)
        return u.scheme == "https" and u.netloc == "play.google.com" and u.path.rstrip("/") == "/store/apps/details" and parse_qs(u.query).get("id") == [package]
    if not page.urls or not all(identity(u) for u in page.urls):
        raise ValueError("unverified listing")
    title = " ".join(page.title_parts).lower()
    if not ("vk" in title or "вконтакте" in title):
        raise ValueError("unverified name")
    text = " ".join(" ".join(page.parts).split())
    if not re.search(r"Updated on|What's new|About this app|Data safety", text, re.I):
        raise ValueError("unverified content")
    result = {"listing":"listed"}
    match = re.search(r"Updated on\s+([A-Za-z]{3,9}\s+\d{1,2},\s+\d{4})", text)
    if match:
        updated = date(match.group(1))
        if updated:
            result["updated_date"] = updated
    # Google Play commonly omits device-specific version and build metadata.
    return result

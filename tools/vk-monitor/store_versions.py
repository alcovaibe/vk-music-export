"""Read-only public listing version adapters; no APKs, accounts or paid APIs."""
import json
import re
import time
import uuid
from http.client import HTTPException
import net
import store_metadata as metadata
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urljoin
from urllib.request import Request, build_opener, HTTPRedirectHandler

LIMIT = 8 * 1024 * 1024
UA = "VK-Music-Export-Upstream-Monitor/1.0"
# Public storefront compatibility parameter, not a credential.
RUSTORE_VERSION_CODE = "247"


class StoreUnavailable(Exception):
    """Fixed diagnostic category, safe to retain publicly."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(url, headers=None, method="GET"):
    req = Request(url, method=method, headers={"User-Agent": UA,
                  "Accept-Language": "ru-RU,ru;q=0.9", **(headers or {})})
    try:
        # Do not forward anonymous session headers to a redirected host.
        opener = build_opener(NoRedirect())
        _, data = net.read(opener, req, LIMIT)
        if len(data) > LIMIT:
            raise StoreUnavailable("response-too-large")
        return data
    except HTTPError as exc:
        raise StoreUnavailable("http-" + str(exc.code)) from None
    except (URLError, OSError, TimeoutError, HTTPException):
        raise StoreUnavailable("network") from None


def decode(data):
    try:
        return json.loads(data)
    except (ValueError, UnicodeError, RecursionError):
        raise StoreUnavailable("store-invalid-json") from None


def objects(value):
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            yield item
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)


def version(value):
    if not isinstance(value, str) or not re.fullmatch(
            r"[0-9][0-9A-Za-z._+-]{0,63}", value.strip()):
        raise StoreUnavailable("store-version-unavailable")
    return value.strip()


def unique_version(values):
    if len(values) != 1:
        raise StoreUnavailable("store-listing-unverifiable")
    return {"version": version(values.pop())}


class StructuredData(HTMLParser):
    def __init__(self):
        super().__init__()
        self.capture = False
        self.buffer = []
        self.blocks = []

    def handle_starttag(self, tag, attrs):
        if tag == "script" and (dict(attrs).get("type") or "").lower() == "application/ld+json":
            self.capture = True
            self.buffer = []

    def handle_data(self, data):
        if self.capture:
            self.buffer.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.capture:
            self.capture = False
            self.blocks.append("".join(self.buffer))


def rustore_version(body, package):
    parser = StructuredData()
    parser.feed(body.decode("utf-8", errors="replace"))
    values = set()
    for block in parser.blocks:
        try:
            data = decode(block)
        except StoreUnavailable:
            continue
        for item in objects(data):
            kind = item.get("@type")
            if kind != "SoftwareApplication" and not (
                    isinstance(kind, list) and "SoftwareApplication" in kind):
                continue
            # The request is already scoped to the exact package; reject any
            # explicit catalog URL that identifies a different package.
            url = item.get("url")
            if isinstance(url, str) and "/catalog/app/" in urlsplit(url).path:
                if urlsplit(url).path.rstrip("/").split("/")[-1] != package:
                    continue
            name = item.get("name", "")
            if not isinstance(name, str) or not (
                    "вконтакте" in name.lower() if package == "com.vkontakte.android"
                    else "музыка" in name.lower() or "music" in name.lower()):
                continue
            if item.get("softwareVersion") is not None:
                values.add(version(item["softwareVersion"]))
    return unique_version(values)


def rustore_metadata_version(body, package, enrich=False):
    data = decode(body)
    if not isinstance(data, dict) or data.get("code") != "OK":
        raise StoreUnavailable("store-listing-unavailable")
    item = data.get("body")
    if not isinstance(item, dict) or not item.get("packageName"):
        raise StoreUnavailable("rustore-metadata-package-missing")
    if item["packageName"] != package:
        raise StoreUnavailable("store-package-mismatch")
    return {"version": version(item.get("versionName")), **(metadata.optional(item, metadata.RUSTORE) if enrich else {})}


class RuStorePage(HTMLParser):
    """Extract canonical listing identity and visible release text, never scripts."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.canonicals = set()
        self.history_links = set()
        self.heading = False
        self.headings = []
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "link" and "canonical" in (attrs.get("rel") or "").lower().split():
            self.canonicals.add(attrs.get("href") or "")
        if tag == "meta" and (attrs.get("property") or "").lower() == "og:url":
            self.canonicals.add(attrs.get("content") or "")
        if tag == "a":
            href = attrs.get("href") or ""
            if "/catalog/app/" in href and ("/versions" in href or "/version" in href):
                self.history_links.add(href)
        if tag == "h1":
            self.heading = True
        if tag in {"script", "style", "template", "noscript", "svg"}:
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag == "h1":
            self.heading = False
        if tag in {"script", "style", "template", "noscript", "svg"}:
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden and data.strip():
            self.parts.append(data.strip())
            if self.heading:
                self.headings.append(data.strip())


def rustore_visible_version(body, package):
    page = RuStorePage()
    page.feed(body.decode("utf-8", errors="replace"))
    expected = "/catalog/app/" + package
    def official_path(url):
        parsed = urlsplit(urljoin("https://www.rustore.ru/", url))
        if parsed.scheme != "https" or parsed.netloc not in {"www.rustore.ru", "rustore.ru"}:
            return None
        return parsed.path.rstrip("/")

    if page.canonicals:
        if any(official_path(url) != expected for url in page.canonicals):
            raise StoreUnavailable("store-package-mismatch")
    else:
        # A missing canonical is not a mismatch. Require two independent
        # identity signals: exact version-history link and the listing H1.
        name = " ".join(page.headings).lower()
        expected_name = ("вконтакте" if package == "com.vkontakte.android" else "vk музыка")
        if expected_name not in name or not any(
                official_path(url) in {expected + "/versions", expected + "/version"}
                for url in page.history_links):
            raise StoreUnavailable("rustore-page-identity-missing")
    text = " ".join(" ".join(page.parts).split())
    # Only the version immediately following the release section heading.
    # Do not match version mentions in reviews, descriptions or history.
    values = set(re.findall(
        r"Что нового\s+(?:Версия\s+)?([0-9][0-9A-Za-z._+-]{0,63})(?=\s|$)",
        text, flags=re.IGNORECASE))
    return unique_version(values)


def fetch_rustore(source):
    package = source["package"]
    url = "https://backapi.rustore.ru/applicationData/overallInfo/" + package
    try:
        return rustore_metadata_version(request(url, {"Accept": "application/json",
                                                      "ruStoreVerCode": RUSTORE_VERSION_CODE}), package, source.get("metadata", False))
    except StoreUnavailable as exc:
        print(f"RuStore {package}: metadata {exc}")
        # A conflicting identity is not a transient failure.
        if str(exc) == "store-package-mismatch":
            raise
    body = request(source["url"], {"Accept": "text/html"})
    try:
        return rustore_version(body, package)
    except StoreUnavailable as exc:
        print(f"RuStore {package}: JSON-LD {exc}")
    try:
        return rustore_visible_version(body, package)
    except StoreUnavailable as exc:
        print(f"RuStore {package}: visible page {exc}")
        raise


def huawei_version(body, package, listing_id, enrich=False):
    data = decode(body)
    if not isinstance(data, dict) or str(data.get("rtnCode")) != "0":
        raise StoreUnavailable("store-listing-unavailable")
    matches = [item for item in objects(data)
               if item.get("appid") == listing_id and item.get("package") == package
               and item.get("versionName") is not None]
    result = unique_version({version(item["versionName"]) for item in matches})
    if enrich:
        optional = [metadata.optional(item, metadata.HUAWEI) for item in matches]
        for key in metadata.FIELDS:
            values = {item[key] for item in optional if key in item}
            if len(values) == 1:
                result[key] = values.pop()
    return result


def samsung_version(body, package, enrich=False):
    data = decode(body)
    main = data.get("DetailMain") if isinstance(data, dict) else None
    if not isinstance(main, dict):
        # Shape-only diagnostic for the undocumented public web API. Never
        # print arbitrary response values, seller information, or body text.
        if isinstance(data, dict):
            keys = sorted(k for k in data if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,40}", k))[:30]
            codes = []
            for key in ("code", "resultCode", "errorCode", "status", "statusCode"):
                value = data.get(key)
                if type(value) is int and -100000 <= value <= 100000:
                    codes.append(f"{key}={value}")
                elif isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,6}", value):
                    codes.append(f"{key}={value}")
            known = {"not found", "no content", "no data", "app not found", "not available",
                     "content not found", "application not found", "success", "fail",
                     "this app is not available in your country", "this app is not available in your country or region"}
            messages = [str(data.get(k, "")).strip().lower().rstrip(".")
                        for k in ("message", "resultMessage", "errorMessage", "errorMsg", "msg")]
            recognized = sorted(set(messages) & known)
            print("Galaxy diagnostic: keys=" + ",".join(keys) + "; codes=" + ",".join(codes)
                  + "; known-message=" + ",".join(recognized)
                  + "; DetailMain=" + type(main).__name__)
        raise StoreUnavailable("store-listing-unavailable")
    for key in ("packageName", "guid"):
        if main.get(key) and main[key] != package:
            raise StoreUnavailable("store-package-mismatch")
    deeplink = main.get("deeplinkUrl")
    if isinstance(deeplink, str) and "ProductDetail/" in deeplink:
        actual = deeplink.split("ProductDetail/", 1)[1].split("?", 1)[0].strip("/")
        if actual != package:
            raise StoreUnavailable("store-package-mismatch")
    return {"version": version(main.get("contentBinaryVersion")), **(metadata.optional(main, metadata.SAMSUNG) if enrich else {})}


def fetch_version(source):
    package = source["package"]
    store = source["store"]
    if store == "rustore":
        return fetch_rustore(source)
    if store == "galaxy-store":
        # Public storefront endpoint; Russian catalog, no seller credentials.
        url = "https://galaxystore.samsung.com/api/detail/" + package + "?cntyCd=" + source.get("country_code", "RUS")
        return samsung_version(request(url, {"Accept": "application/json"}), package, source.get("metadata", False))
    if store == "appgallery":
        # Anonymous web-client session, issued by the storefront itself.
        # No persistent identity, account credential or challenge bypass.
        host = "https://web-dre.hispace.dbankcloud.com"
        headers = {"Identity-Id": str(uuid.uuid4()), "Accept": "application/json"}
        code = decode(request(host + "/edge/webedge/getInterfaceCode", headers, "POST"))
        if not isinstance(code, str) or not code or len(code) > 1024 or not code.isascii() or not code.isprintable():
            raise StoreUnavailable("store-session-unavailable")
        headers["Interface-Code"] = code + "_" + str(int(time.time() * 1000))
        url = host + "/edge/uowap/index?" + urlencode({
            "method": "internal.getTabDetail", "serviceType": "20",
            "reqPageNum": "1", "uri": "app|" + source["listing_id"],
            "maxResults": "25", "zone": source.get("zone", ""), "locale": source.get("locale", "ru_RU"),
        })
        return huawei_version(request(url, headers), package, source["listing_id"], source.get("metadata", False))
    raise ValueError("Unsupported store")


def fetch_catalog(source):
    try:
        if source["store"] in {"galaxy-store", "appgallery"}:
            # A returned listing is a public request observation, not verified country eligibility.
            return {"listing": "listed", **fetch_version({**source, "metadata": True})}
        if source["store"] == "apple":
            return metadata.apple_lookup(request(source["url"], {"Accept":"application/json"}), source["app_id"])
        if source["store"] == "google-play":
            try:
                body = request(source["url"], {"Accept":"text/html", "Accept-Language":"en-US,en;q=0.9"})
            except StoreUnavailable as exc:
                if str(exc) == "http-404":
                    return {"listing":"not-listed"}
                raise
            return metadata.play_listing(body, source["package"])
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise StoreUnavailable("store-listing-unverifiable") from None
    raise ValueError("Unsupported catalog")

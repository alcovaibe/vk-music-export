"""Read-only public listing version adapters; no APKs, accounts or paid APIs."""
import json
import re
import time
import uuid
from datetime import datetime, timezone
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


def huawei_detail_cards(data):
    # Recommendation tiles can carry package names, versions and unrelated
    # numeric ZONE values. Only the detail card describes the requested app.
    if "layoutData" not in data:
        return data.get("data") if isinstance(data.get("data"), list) else []
    layouts = data["layoutData"]
    if not isinstance(layouts, list):
        return []
    return [card for layout in layouts
            if isinstance(layout, dict) and layout.get("layoutName") == "detailhiddencard"
            and isinstance(layout.get("dataList"), list)
            for card in layout["dataList"]]


def huawei_version(body, package, listing_id, enrich=False, region=None):
    data = decode(body)
    if not isinstance(data, dict) or str(data.get("rtnCode")) != "0":
        raise StoreUnavailable("store-listing-unavailable")
    matches = [item for item in huawei_detail_cards(data)
               if isinstance(item, dict) and item.get("appid") == listing_id
               and item.get("package") == package]
    if len(matches) != 1:
        raise StoreUnavailable("store-listing-unverifiable")
    card = matches[0]
    result = {"version": version(card.get("versionName"))}
    if enrich:
        result.update(metadata.optional(card, metadata.HUAWEI))
    if region:
        # Exact country fields on the target only. Neither request parameters
        # nor recommendations prove regional distribution.
        echoes = [card[key] for key in ("countryCode", "regionCode") if key in card]
        if any(value != region for value in echoes):
            raise StoreUnavailable("store-region-unverified")
        # Preserve only bounded detail-card fields. An echoed country confirms
        # the response context, never the right to install or download an app.
        info = {"country_echo": echoes[0] if echoes else ""}
        for key in ("btnDisable", "nonAdaptType"):
            value = card.get(key)
            if type(value) is int and 0 <= value <= 99:
                info[key] = value
        result["appgallery"] = info
        print(f"AppGallery detail: package={package}; requested={region}; "
              f"country-echo={'match' if echoes else 'missing'}; "
              f"btnDisable={info.get('btnDisable','unknown')}; "
              f"nonAdaptType={info.get('nonAdaptType','unknown')}")
    return result


def samsung_version(body, package, enrich=False, *, require_identity=False):
    data = decode(body)
    main = data.get("DetailMain") if isinstance(data, dict) else None
    if not isinstance(main, dict):
        raise StoreUnavailable("store-listing-unavailable")
    # A cached/partial card in an error envelope is not a release.
    for part in (data, main):
        if part.get("errCode") not in (None, 0, "0", "0000", "") or part.get("errMsg"):
            raise StoreUnavailable("store-listing-unverifiable")
    identified = False
    for key in ("packageName", "guid"):
        if main.get(key) and main[key] != package:
            raise StoreUnavailable("store-package-mismatch")
        identified = identified or main.get(key) == package
    deeplink = main.get("deeplinkUrl")
    if isinstance(deeplink, str) and "ProductDetail/" in deeplink:
        actual = deeplink.split("ProductDetail/", 1)[1].split("?", 1)[0].strip("/")
        if actual != package:
            raise StoreUnavailable("store-package-mismatch")
        identified = identified or deeplink.partition("?")[0].rstrip("/") == "samsungapps://ProductDetail/" + package
    if require_identity and not identified:
        raise StoreUnavailable("store-listing-unverifiable")
    return {"version": version(main.get("contentBinaryVersion")), **(metadata.optional(main, metadata.SAMSUNG) if enrich else {})}


def getapps_version(body, package, listing_id, enrich=False):
    # Read only the primary app object. Recommendations and descriptions are
    # not release evidence, even if they happen to contain the requested name.
    data = decode(body)
    item = data.get("app") if isinstance(data, dict) else None
    if not isinstance(item, dict):
        # Empty successful envelopes also occur for unknown packages. Do not
        # infer removal from them, HTTP failures, or a storefront error page.
        raise StoreUnavailable("store-listing-unverifiable")
    if item.get("packageName") != package:
        raise StoreUnavailable("store-package-mismatch")
    actual_id = item.get("appId")
    if type(actual_id) not in (str, int) or str(actual_id) != listing_id:
        raise StoreUnavailable("store-listing-unverifiable")
    result = {"version": version(item.get("versionName"))}
    if result["version"] == "0":
        raise StoreUnavailable("store-version-unavailable")
    if enrich:
        result.update(metadata.optional(item, metadata.XIAOMI))
        updated = metadata.number(item.get("updateTime"))
        if updated is not None and updated >= 10**12:
            try:
                # The public web client exposes Unix milliseconds, not a local
                # formatted date. Retain the UTC day, never volatile timestamps.
                day = datetime.fromtimestamp(updated / 1000, timezone.utc).date().isoformat()
                if metadata.date(day) == day:
                    result["updated_date"] = day
            except (ValueError, OverflowError, OSError):
                pass
    return result


def fetch_version(source):
    package = source["package"]
    store = source["store"]
    if store == "rustore":
        return fetch_rustore(source)
    if store == "xiaomi-getapps":
        # Same anonymous JSON endpoint used by the official GetApps website.
        # No device identifiers, cookies, account, APKs or region assertions.
        url = "https://global.app.mi.com/intl/web/api/app?" + urlencode({"packageName": package})
        return getapps_version(request(url), package, source["listing_id"], source.get("metadata", False))
    if store == "galaxy-store":
        # Apply the same diagnostics and country checks to the primary version
        # source and regional catalog probes. A denial is not a version result.
        result = galaxy_catalog({**source,"country_code":source.get("country_code","RUS")})
        code = metadata.unresolved_code(result)
        if code:
            raise StoreUnavailable(metadata.catalog_failure(result))
        if result.get("listing") != "listed":
            raise StoreUnavailable("store-listing-unavailable")
        return ({k:v for k,v in result.items() if k != "listing"} if source.get("metadata") else {"version":result["version"]})
    if store == "appgallery":
        region = source.get("region")
        if source.get("scope") == "experimental-zone" and (
                not isinstance(region, str) or not re.fullmatch("[A-Z]{2}", region)
                or source.get("zone") != region):
            raise StoreUnavailable("store-region-unverified")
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
        return huawei_version(request(url, headers), package, source["listing_id"],
                              source.get("metadata", False), region)
    raise ValueError("Unsupported store")



# Public control identifiers, no accounts or content downloads. Only used for
# ambiguous error envelopes, and cached within one process.
GALAXY_POSITIVE = "com.sec.android.app.sbrowser"
GALAXY_NEGATIVE = "org.example.vkmonitor.nonexistent"
_galaxy_controls = {}


def galaxy_url(package, country):
    return "https://galaxystore.samsung.com/api/detail/" + package + "?cntyCd=" + country


def galaxy_error(data):
    if not isinstance(data, dict) or isinstance(data.get("DetailMain"), dict):
        return None
    code, msg, country = data.get("errCode"), data.get("errMsg"), data.get("countryCode")
    if type(code) is int:
        code = str(code)
    if (not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", code)
            or not isinstance(msg, str) or not msg.strip() or len(msg) > 500
            or not isinstance(country, str) or not re.fullmatch(r"[A-Z]{2,3}", country)):
        return None
    return code, " ".join(msg.lower().split()).rstrip(".!"), country


def galaxy_region(data, country, region=None):
    accepted = {country,region or country}
    if country == "RUS":
        accepted.add("RU")
    if isinstance(data, dict):
        # A missing echo does not establish region eligibility. Conflicting
        # public country fields must never be accepted, including success data.
        fields = [data.get("countryCode")]
        if isinstance(data.get("DetailMain"), dict):
            fields.append(data["DetailMain"].get("countryCode"))
        if any(value is not None and (not isinstance(value,str) or value not in accepted) for value in fields):
            raise StoreUnavailable("store-region-unverified")
    return accepted


def galaxy_language_check(source, original_error):
    """Recheck the same public catalog without the default Russian locale."""
    package, country = source["package"], source["country_code"]
    body = request(galaxy_url(package, country), {"Accept": "application/json", "Accept-Language": "en"})
    data = decode(body)
    galaxy_region(data, country, source.get("region"))
    if not isinstance(data, dict):
        raise StoreUnavailable("store-listing-unverifiable")
    if any(data.get(key) not in (None, package) for key in ("packageName", "guid")):
        raise StoreUnavailable("store-package-mismatch")
    # Compare the complete normalized code, package-bearing message and
    # country. Two matching denials are a diagnostic, never a listing.
    if galaxy_error(data) == original_error:
        return None
    main = data.get("DetailMain")
    # An unscoped/default listing cannot override an explicit catalog denial.
    if not isinstance(main, dict) or not (data.get("countryCode") or main.get("countryCode")):
        raise StoreUnavailable("store-region-unverified")
    details = samsung_version(body, package, True, require_identity=True)
    if details["version"] == "0":
        raise StoreUnavailable("store-version-unavailable")
    # Localized descriptions can differ between two reads of the same build.
    details.pop("release_notes_sha256", None)
    details.pop("developer_sha256", None)
    return {"listing": "listed", **details}


def galaxy_catalog(source):
    package = source["package"]
    country = source["country_code"]
    body = request(galaxy_url(package, country), {"Accept":"application/json"})
    data = decode(body)
    accepted = galaxy_region(data,country,source.get("region"))
    error = galaxy_error(data)
    if error is None:
        return {"listing":"listed", **samsung_version(body, package, True)}
    code, message, actual = error
    # Error code and country are bounded public machine fields, never log
    # free-form error messages. Match only narrowly defined public phrases.
    print(f"Galaxy diagnostic: errCode={code}; countryCode={actual}")
    if actual not in accepted:
        raise StoreUnavailable("store-region-unverified")
    # Observed in live CI for both official packages. Samsung does not publish
    # their meanings for this web API. Record the denial, not app absence.
    if code in metadata.CATALOG_UNRESOLVED_CODES:
        result = {"listing":"unresolved", "catalog_error":code,
                  "catalog_message_sha256":metadata.text_hash(message)}
        # Interpret only the observed combination of code, package and text.
        # Unknown/localized wording stays unresolved without a specific reason.
        phrases = {"9901":"this content is suspended or terminated or unknown status",
                   "9904":"this country or mcc is not supported by this content"}
        prefix = phrases[code] + " (" + package.lower() + "/"
        if message.startswith(prefix) and re.fullmatch(r"[a-z0-9:/.-]{1,160}\)", message[len(prefix):]):
            result["catalog_reason"] = metadata.GALAXY_REASONS[code]
            if net.RETRY_AT <= time.time():
                try:
                    listing = galaxy_language_check(source, error)
                except StoreUnavailable:
                    # Preserve the original diagnostic and any transport cooldown.
                    print("Galaxy language check: unverified")
                else:
                    if listing is None:
                        print("Galaxy language check: same catalog denial")
                        result["catalog_repeated"] = True
                        return result
                    print("Galaxy language check: matching regional card")
                    return listing
        return result
    explicit = {
        "not found", "no content", "app not found", "content not found",
        "application not found", "this app is not available in your country",
        "this app is not available in your country or region",
        "this content is not available in your country",
        "this content is not available in your country or region",
        "the app is not available in your country",
        "the app is not available in your country or region",
    }
    # Even a recognizable public not-found message is cross-checked against
    # a known listing in the same requested catalog to avoid catalog-wide errors.
    # Experimental regions remain diagnostic-only and do not spend extra calls.
    if source.get("scope", "").startswith("experimental-"):
        raise StoreUnavailable("store-listing-unavailable")
    if country not in _galaxy_controls:
        positive = request(galaxy_url(GALAXY_POSITIVE, country), {"Accept":"application/json"})
        samsung_version(positive, GALAXY_POSITIVE)
        positive_data = decode(positive)
        galaxy_region(positive_data,country,source.get("region"))
        negative = galaxy_error(decode(request(galaxy_url(GALAXY_NEGATIVE, country), {"Accept":"application/json"})))
        if negative is None or negative[2] != actual:
            raise StoreUnavailable("store-negative-control-unverified")
        _galaxy_controls[country] = negative
    negative = _galaxy_controls[country]
    if error == negative or (message in explicit and code == negative[0]):
        return {"listing":"not-listed"}
    raise StoreUnavailable("store-listing-unavailable")


def fetch_catalog(source):
    try:
        if source["store"] == "galaxy-store":
            return galaxy_catalog(source)
        if source["store"] == "appgallery":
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

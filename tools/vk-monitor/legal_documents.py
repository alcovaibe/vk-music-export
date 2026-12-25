"""Fingerprint public legal documents; changes are review signals, not legal conclusions."""
from collections import Counter
import hashlib
from html.parser import HTMLParser
import json
import re
import unicodedata

MAX_BLOCKS = 800
MAX_TEXT = 300000
HASH = re.compile(r"[a-f0-9]{64}\Z")
CLAUSE = re.compile(r"\d{1,3}(?:\.\d{1,3}){0,5}\Z")
IDENTITY = {
    "api-rules": r"правила\s+(?:использования\s+)?(?:публичного\s+)?api|правила\s+платформы|api\s+(?:terms|rules)|platform\s+(?:terms|rules)",
    "terms": r"пользовательск\w+\s+соглашени\w+|правила\s+пользования|лицензионн\w+\s+соглашени\w+|условия\s+использования|terms\s+of\s+(?:use|service)|user\s+agreement",
    "privacy": r"политика\s+конфиденциальности|политика\s+обработки\s+персональных\s+данных|правила\s+защиты\s+информации|privacy\s+policy",
    "music-terms": r"пользовательск\w+\s+соглашени\w+|правила\s+пользования|лицензионн\w+\s+соглашени\w+|условия\s+использования|terms\s+of\s+(?:use|service)|user\s+agreement|license\s+agreement",
    "music-license": r"лицензионн\w+\s+соглашени\w+|условия\s+использования|license\s+agreement|terms\s+of\s+use",
}
IDENTITY["music-privacy"] = IDENTITY["privacy"]
TOPICS = {
    "api-access": r"\bapi\b|программн\w+\s+интерфейс|метод\w*\s+api|лимит\w*|rate.limit",
    "authentication": r"авторизац\w*|аутентификац\w*|токен\w*|ключ\w*\s+доступа|vk\s*id|authenticat\w*|access\s+token|credential",
    "download-offline": r"скачив\w*|загруз\w*|офлайн|оффлайн|автономн\w*\s+хранилищ|download\w*|offline",
    "automation": r"автоматиз\w*|бот\w*\b|скрипт\w*|парсинг|скрейпинг|scrap\w*|automati\w*|robot\w*|bot\b",
    "content-rights": r"авторск\w*\s+прав|смежн\w*\s+прав|правообладател\w*|фонограмм\w*|аудиозапис\w*|музыкальн\w*|copyright|licen[cs]\w*|intellectual\s+property",
    "data-privacy": r"персональн\w*\s+данн|конфиденциальн\w*|пользовательск\w*\s+данн|обработк\w*\s+данн|personal\s+data|privacy|data\s+processing",
    "storage-transfer": r"хранен\w*|хранить|передач\w*|передав\w*|треть\w*\s+лиц|удален\w*|удалён\w*|retention|storage|transfer|third.part",
    "restrictions": r"запрещ\w*|огранич\w*|блокиров\w*|прекращ\w*|приостанов\w*|prohibit\w*|restrict\w*|suspend\w*|terminat\w*",
    "subscription": r"подписк\w*|тариф\w*|оплат\w*|платн\w*|subscription|payment|billing",
    "liability": r"ответственност\w*|возмещен\w*|убыт\w*|претензи\w*|liabilit\w*|indemn\w*|damages",
}
COMPILED = {k:re.compile(v,re.I) for k,v in TOPICS.items()}
VOID = set("area base br col embed hr img input link meta param source track wbr".split())
BREAK = set("address article blockquote br dd div dl dt h1 h2 h3 h4 h5 h6 hr li main ol p pre section table td th tr ul".split())
SKIP = set("script style noscript template svg nav footer aside form button iframe".split())
CHROME = re.compile(r"^(?:войти|регистрация|зарегистрироваться|вернуться назад|назад|вконтакте|vk|vk id|vk музыка|english|русский|политика использования cookie|принять все cookie|accept all cookies|log in|sign in)$", re.I)
CHALLENGE = re.compile(r"checking your browser|access denied|just a moment|проверка браузера|captcha|подтвердите, что вы не робот",re.I)


class DocumentParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.all = []
        self.main = []
        self.title = []
        self.challenge_form = False

    def boundary(self):
        if not any(item[1] for item in self.stack):
            self.all.append("\n")
            if any(item[2] for item in self.stack):
                self.main.append("\n")

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form" and re.search(r"captcha|challenge",attrs.get("action") or "",re.I):
            self.challenge_form = True
        if tag in BREAK:
            self.boundary()
        skip = (tag in SKIP or tag in {"head","title"} or "hidden" in attrs
                or attrs.get("aria-hidden") == "true"
                or attrs.get("role") in {"navigation","banner","contentinfo"}
                or bool(re.search(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)",attrs.get("style") or "",re.I)))
        main = tag in {"main","article"} or attrs.get("role") == "main"
        if tag not in VOID:
            self.stack.append((tag,skip,main))

    def handle_endtag(self, tag):
        if tag in BREAK:
            self.boundary()
        for i in range(len(self.stack)-1,-1,-1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag,attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_data(self, data):
        if any(tag == "title" for tag,_,_ in self.stack):
            self.title.append(data)
        if any(item[1] for item in self.stack):
            return
        # Source line wrapping is not a paragraph boundary.
        data = re.sub(r"\s+", " ",data)
        self.all.append(data)
        if any(item[2] for item in self.stack):
            self.main.append(data)


def normalized(value):
    return " ".join(unicodedata.normalize("NFC",value).replace("\u00ad","").split())


def blocks(parts):
    return [s for line in "".join(parts).split("\n") if (s:=normalized(line)) and not CHROME.fullmatch(s)]


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,separators=(",",":"),sort_keys=True).encode()).hexdigest()


class DocumentUnverified(ValueError):
    def __init__(self, reason, characters=0, block_count=0):
        self.reason = reason
        self.characters = characters
        self.block_count = block_count
        super().__init__(reason)


def extract(body, document):
    if document not in IDENTITY:
        raise ValueError("Unknown legal document")
    parser=DocumentParser()
    parser.feed(body.decode("utf-8-sig",errors="strict"))
    title=normalized("".join(parser.title))
    if parser.challenge_form or CHALLENGE.search(title) or re.fullmatch(r"(?:вход|авторизация|login|sign in)(?:\s*[-|–]\s*.*)?",title,re.I):
        raise DocumentUnverified("challenge")
    reason = "structure"
    characters = block_count = 0
    for parts in (parser.main,parser.all):
        lines=blocks(parts)
        text="\n".join(lines)
        characters, block_count = len(text), len(lines)
        if CHALLENGE.search(text[:250]):
            raise DocumentUnverified("challenge", characters, block_count)
        if len(text)<800:
            reason = "short"
            continue
        if len(text)>MAX_TEXT or len(lines)>MAX_BLOCKS:
            reason = "oversized"
            continue
        if len(lines)<3:
            reason = "structure"
            continue
        if (not re.search(IDENTITY[document],title+" "+text[:3500],re.I)
                or not re.search(r"пользовател|правообладател|разработчик|персональн|соглашени|лицензи|user|agreement|license|personal\s+data|developer",text,re.I)
                or not re.search(r"вконтакте|\bvk\b|в\s+контакте",title+" "+text,re.I)):
            reason = "identity"
            continue
        if document in {"music-license","music-terms"} and not re.search(r"музык|music|фонограмм|аудиозапис",title+" "+text,re.I):
            reason = "service-identity"
            continue
        if document == "music-privacy" and not re.search(
                r"(?:vk|вк|вконтакте)\s*(?:музык\w*|music)\b", title+" "+text[:3500], re.I):
            reason = "service-identity"
            continue
        if document in {"privacy","music-privacy"} and not re.search(r"персональн\w*\s+данн|personal\s+data|информаци\w*\s+о\s+пользовател",text,re.I):
            reason = "privacy-identity"
            continue
        records=[]
        for line in lines:
            number=re.match(r"^(\d{1,3}(?:\.\d{1,3}){0,5})[.)]?\s+",line)
            records.append({"sha256":digest(line),"clause":number.group(1) if number else "",
                            "topics":[k for k,p in sorted(COMPILED.items()) if p.search(line)]})
        return {"document_sha256":digest(records),"blocks":records}
    raise DocumentUnverified(reason,characters,block_count)


def valid(value):
    if not isinstance(value,dict) or set(value)!={"document_sha256","blocks"}:
        return False
    fingerprint=value["document_sha256"]
    records=value["blocks"]
    if not isinstance(fingerprint,str) or not HASH.fullmatch(fingerprint) or not isinstance(records,list) or not 3<=len(records)<=MAX_BLOCKS:
        return False
    for b in records:
        if not isinstance(b,dict) or set(b)!={"sha256","clause","topics"}:
            return False
        if not isinstance(b["sha256"],str) or not HASH.fullmatch(b["sha256"]) or not isinstance(b["clause"],str) or (b["clause"] and not CLAUSE.fullmatch(b["clause"])):
            return False
        topics=b["topics"]
        if not isinstance(topics,list) or not all(isinstance(t,str) and t in TOPICS for t in topics) or topics!=sorted(set(topics)):
            return False
    return digest(records)==fingerprint


def changed_records(old,new):
    old_counts=Counter(b["sha256"] for b in old)
    new_counts=Counter(b["sha256"] for b in new)
    def take(records,counts):
        found=[]
        for b in records:
            if counts[b["sha256"]]>0:
                found.append(b)
                counts[b["sha256"]]-=1
        return found
    return take(old,old_counts-new_counts),take(new,new_counts-old_counts)


def describe(old,new):
    removed,added=changed_records(old["blocks"],new["blocks"])
    topics=sorted({t for b in removed+added for t in b["topics"]})
    clauses=sorted({b["clause"] for b in removed+added if b["clause"]})
    if not removed and not added:
        level="LEGAL_DOCUMENT_ORDER_CHANGED"
    elif topics:
        level="LEGAL_RELEVANT_TEXT_CHANGED"
    else:
        level="LEGAL_OTHER_TEXT_CHANGED"
    return "\n".join([level,
                      "Previous SHA-256: "+old["document_sha256"],
                      "Observed SHA-256: "+new["document_sha256"],
                      f"Removed/changed blocks: {len(removed)}; added/changed blocks: {len(added)}",
                      "Review topics: "+(", ".join(topics) or "not classified"),
                      "Clause numbers (up to 40): "+(", ".join(clauses[:40]) or "unavailable"),
                      "Keyword-based review signal; inspect the official text and obtain legal advice if needed. No automatic legal determination."])

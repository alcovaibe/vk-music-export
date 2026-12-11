"""Temporary PR159 checksum candidate audit; removed before final merge."""
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tomllib
import urllib.request
import xml.etree.ElementTree as ET

NS = {"v": "https://schema.gradle.org/dependency-verification"}
INIT = r"""
gradle.projectsEvaluated {
    def app = rootProject.project(':app')
    app.tasks.register('resolveDependencyCandidateArtifacts') {
        doLast {
            def names = new LinkedHashSet<String>()
            app.file('gradle.lockfile').eachLine { line ->
                if (!line.startsWith('#') && line.contains('=')) names.addAll(line.split('=', 2)[1].split(','))
            }
            app.configurations.findAll { c ->
                c.canBeResolved && (names.contains(c.name) || c.name.startsWith('kotlin'))
            }.sort { it.name }.each { c ->
                def files = c.incoming.artifactView {
                    componentFilter { id -> id instanceof org.gradle.api.artifacts.component.ModuleComponentIdentifier }
                }.files.files
                println("CANDIDATE_RESOLVED " + c.name + " " + files.size())
            }
        }
    }
}
"""
def git(*args):
    return subprocess.check_output(["git", *args]).decode()
def fingerprint(node):
    return (node.tag, tuple(sorted(node.attrib.items())), tuple(fingerprint(x) for x in node))
def entries(data):
    return {(c.get("group"), c.get("name"), c.get("version"), a.get("name")): a
            for c in ET.fromstring(data).findall(".//v:component", NS) for a in c}
def blob(data):
    return subprocess.check_output(["git", "hash-object", "--stdin"], input=data.encode()).decode().strip()
catalog = tomllib.loads(Path("gradle/libs.versions.toml").read_text())
assert catalog["versions"]["kotlin"] == "2.4.21"
assert catalog["versions"]["composeBom"] == "2026.12.00"
if os.environ.get("CANDIDATE_PHASE") == "init":
    Path(os.environ["RUNNER_TEMP"], "dependency-candidates.gradle").write_text(INIT)
    raise SystemExit(0)

base_commit = git("rev-parse", "origin/" + os.environ["GITHUB_BASE_REF"]).strip()
old = git("show", base_commit + ":gradle/verification-metadata.xml")
new = Path("gradle/verification-metadata.xml").read_text()
before, after = entries(old), entries(new)
assert before.keys() <= after.keys(), "Existing trusted artifact removed"
assert all(fingerprint(before[k]) == fingerprint(after[k]) for k in before), "Existing trust entry changed"
assert fingerprint(ET.fromstring(old).find("v:configuration", NS)) == fingerprint(ET.fromstring(new).find("v:configuration", NS))
added = sorted(after.keys() - before.keys())
assert added, "No candidate checksums"
for group, name, version, filename in added:
    assert group == "androidx.compose" or group.startswith("androidx.compose."), (group, name, version)
    assert version == ("2026.12.00" if name == "compose-bom" else "1.13.1")
    node = after[group, name, version, filename]
    assert len(node) == 1 and node[0].tag.endswith("sha256") and len(node[0]) == 0
    assert re.fullmatch("[0-9a-f]{64}", node[0].get("value", ""))
cache = Path(os.environ.get("GRADLE_USER_HOME", str(Path.home() / ".gradle"))) / "caches/modules-2/files-2.1"
def audit(key):
    group, name, version, filename = key
    expected = after[key][0].get("value")
    actual = next((p for p in (cache / group / name / version).glob("*/" + filename)
                   if hashlib.sha256(p.read_bytes()).hexdigest() == expected), None)
    assert actual is not None, ("Missing cached artifact", key)
    base = "https://dl.google.com/dl/android/maven2/" + group.replace(".", "/") + "/" + name + "/" + version + "/"
    if filename.endswith(".aar") and version not in filename:
        url = base + name + "-" + version + ".module"
        with urllib.request.urlopen(url, timeout=45) as response:
            module = json.load(response)
        files = [f for v in module.get("variants", []) for f in v.get("files", []) if f.get("name") == filename]
        assert files and {f.get("sha256") for f in files} == {expected}, ("Published module digest mismatch", key)
        method = "official published module SHA256 and cached bytes"
    else:
        url = base + filename
        with urllib.request.urlopen(url, timeout=60) as response:
            digest = hashlib.sha256(response.read()).hexdigest()
        assert digest == expected, ("Independent official artifact digest mismatch", key)
        method = "independent official HTTPS artifact download"
    return {"coordinate": key, "sha256": expected, "source": url, "verification": method, "verified": True}
with concurrent.futures.ThreadPoolExecutor(4) as pool:
    results = list(pool.map(audit, added))
pattern = re.compile(r"^      <component\b.*?^      </component>\n", re.M | re.S)
old_components = {k[:3] for k in before}
blocks = []
for block in pattern.findall(new):
    e = ET.fromstring(block)
    key = e.get("group"), e.get("name"), e.get("version")
    if key not in old_components:
        blocks.append((key, block))
insert = "".join(block for _, block in sorted(blocks))
normalized = old.replace("   </components>", insert + "   </components>")
assert {k: fingerprint(v) for k, v in entries(normalized).items()} == {k: fingerprint(v) for k, v in after.items()}
old_lock = git("show", base_commit + ":app/gradle.lockfile")
new_lock = Path("app/gradle.lockfile").read_text()
def locks(text):
    return dict(line.split("=", 1) for line in text.splitlines() if line and not line.startswith("#"))
a, b = locks(old_lock), locks(new_lock)
assert {k: v for k, v in a.items() if not k.startswith("androidx.compose") and k != "empty"} == {
        k: v for k, v in b.items() if not k.startswith("androidx.compose") and k != "empty"}, "Unrelated lock changes"
assert not any(k.startswith("androidx.compose") and k.endswith(":1.13.0") for k in b)
assert tomllib.loads(Path("gradle/libs.versions.toml").read_text())["versions"]["kotlin"] == "2.4.21"
payload = {"base_commit": base_commit,
           "metadata_before_blob": git("rev-parse", base_commit + ":gradle/verification-metadata.xml").strip(),
           "metadata_insert": insert, "metadata_after_blob": blob(normalized),
           "lockfile": new_lock, "lock_after_blob": blob(new_lock),
           "audit": results, "kotlin": "2.4.21", "bom": "2026.12.00"}
text = json.dumps(payload, ensure_ascii=True)
print("VK_DEP_CANDIDATES_VALIDATED", len(results), "existing trust unchanged; Kotlin 2.4.21", flush=True)
for index, offset in enumerate(range(0, len(text), 6000)):
    print("VK_DEP_CANDIDATE_CHUNK", index, json.dumps(text[offset:offset+6000]), flush=True)

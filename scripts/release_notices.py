"""Put licence texts, a source statement and an SPDX SBOM into a package, and build its source archive.

config/workstation-notices.json names the components of the bundle, config/filter-lists.json the ad-block
lists, and config/licenses the texts that no build input carries. A component without a text, a bundled file
no component claims, a package version other than the locked one, or a patch that differs from its record
stops packaging.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import filter_lists
from linux_product import Product, runtime_sources
from script_support import JsonObject, ScriptFailure

LEGAL_FILE = re.compile(r"(?:un)?licen[cs]e|copying|copyright|notice", re.IGNORECASE)
COPYLEFT = re.compile(r"GPL|MPL")
LICENSE_REF = re.compile(r"LicenseRef-[A-Za-z0-9.-]+")
STATEMENT = "CORRESPONDING-SOURCE.txt"
NOTICES = "NOTICES.txt"
MANIFEST = "package-manifest.json"
REPOSITORY = "https://github.com/laputa-systems/chromium-build"
STAGED_CATALOG = "resources/helium_adblock/assets/assets.json"
SOURCE_FILTERS = "third_party/adblock_filters"
SBOM_NAME = "chromium-desktop.spdx.json"
PRODUCER = "chromium-build"


@dataclass(frozen=True)
class Inputs:
    root: Path
    work: Path
    producer_tree: Path
    product: Product

    @property
    def source(self) -> Path:
        return self.work / "src"

    @property
    def downloads(self) -> Path:
        return self.work / "inputs"

    @property
    def metadata(self) -> Path:
        return self.work / "metadata"


@dataclass
class Component:
    name: str
    version: str
    license: str
    declared_by: str
    files: list[str]
    texts: dict[str, bytes]
    source: list[str]
    source_by: str = ""
    note: str = ""
    purl: str = ""
    directory: str = ""
    patches: list[str] = field(default_factory=list)


def digest(path: Path, algorithm: str = "sha256") -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, algorithm).hexdigest()


def read_json(path: Path) -> JsonObject:
    return json.loads(path.read_text(encoding="utf-8"))


def producer_identity(inputs: Inputs) -> tuple[str, datetime]:
    """Return the commit and date of the repository tree, which must hold the scripts and config in use."""
    with tarfile.open(inputs.producer_tree) as archive:
        commit = archive.pax_headers.get("comment", "")
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ScriptFailure(f"{inputs.producer_tree} is not a git archive of a commit")
        recorded = {}
        modified = 0
        for member in archive.getmembers():
            modified = max(modified, int(member.mtime))
            relative = PurePosixPath(member.name).relative_to(PRODUCER)
            if member.isfile() and relative.parts[0] in {"config", "scripts"}:
                stream = archive.extractfile(member)
                assert stream is not None
                recorded[relative.as_posix()] = hashlib.sha256(stream.read()).hexdigest()
    installed = {
        path.relative_to(inputs.root).as_posix(): digest(path)
        for directory in ("config", "scripts")
        for path in (inputs.root / directory).rglob("*")
        if path.is_file() and path.suffix != ".pyc"
    }
    if changed := sorted(name for name in recorded.keys() | installed.keys() if recorded.get(name) != installed.get(name)):
        raise ScriptFailure(f"the builder image does not match commit {commit}; rebuild it: {changed[:5]}")
    return commit, datetime.fromtimestamp(modified, UTC)


def tar_text(archive: Path, pattern: str) -> bytes:
    with tarfile.open(archive) as bundle:
        found = [member for member in bundle.getmembers() if member.isfile() and fnmatch.fnmatchcase(member.name, pattern)]
        if len(found) != 1:
            raise ScriptFailure(f"{archive.name} holds {len(found)} files matching {pattern}, want one")
        stream = bundle.extractfile(found[0])
        assert stream is not None
        return stream.read()


def licence_text(reference: str, inputs: Inputs, lock: JsonObject, origins: JsonObject) -> tuple[str, bytes]:
    kind, separator, location = reference.partition(":")
    if not separator:
        path = inputs.root / "config/licenses" / reference
        if not path.is_file():
            raise ScriptFailure(f"missing licence text {path}")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != origins.get(reference, {}).get("sha256"):
            raise ScriptFailure(f"licence text {reference} does not match config/licenses/sources.json")
        name = path.name
    elif kind == "source":
        path = inputs.source / location
        if not path.is_file():
            raise ScriptFailure(f"missing licence text {path}")
        data, name = path.read_bytes(), path.name
    elif kind == "repo":
        data, name = tar_text(inputs.producer_tree, f"{PRODUCER}/{location}"), PurePosixPath(location).name
    elif kind == "input":
        entry, _, pattern = location.partition(":")
        data, name = tar_text(inputs.downloads / lock["source_inputs"][entry]["filename"], pattern), PurePosixPath(pattern).name
    else:
        raise ScriptFailure(f"unknown licence text reference {reference}")
    if not data.strip():
        raise ScriptFailure(f"licence text {reference} is empty")
    return name, data


def gather_texts(owner: str, references: list[str], inputs: Inputs, lock: JsonObject, origins: JsonObject) -> dict[str, bytes]:
    texts: dict[str, bytes] = {}
    for reference in references:
        name, data = licence_text(reference, inputs, lock, origins)
        if texts.setdefault(name, data) != data:
            name = f"{PurePosixPath(reference).parent.as_posix().removeprefix('source:').replace('/', '-')}-{name}"
            texts[name] = data
    if not texts:
        raise ScriptFailure(f"{owner} has no licence text")
    return texts


def locked_input(name: str, lock: JsonObject) -> str:
    entry = lock["chromium"] if name == "chromium" else lock["source_inputs"][name]
    return f"{entry.get('url') or entry['archive_url']} sha512:{entry.get('sha512') or entry['archive_sha512']}"


def bundle_components(notices: JsonObject, inputs: Inputs, lock: JsonObject, origins: JsonObject) -> list[Component]:
    resolved = set(read_json(inputs.product.package_lock)["resolved"])
    linux_arch = lock["toolchain"]["architectures"][inputs.product.arch]["linux_arch"]
    components = []
    for entry in notices["components"]:
        if inputs.product.arch not in entry.get("architectures", ["amd64", "arm64"]):
            continue
        name = entry["name"]
        packages = entry.get("packages", [])
        if missing := sorted(set(packages) - resolved):
            raise ScriptFailure(f"{name}: {missing} is not in {inputs.product.package_lock.name}; review its licence and source")
        if COPYLEFT.search(entry["license"]) and not (entry.get("source_inputs") or entry.get("source_by")):
            raise ScriptFailure(f"{name} is under {entry['license']} and names no source")
        source = [locked_input(item, lock) for item in entry.get("inputs", [])]
        if "source" in entry:
            source.append(entry["source"] + (f" sha512:{entry['source_sha512']}" if "source_sha512" in entry else ""))
        source += [
            f"{item['url']} sha512:{item['sha512']}"
            for item in (notices["source_inputs"][key] for key in entry.get("source_inputs", []))
            if item["url"] != entry.get("source")
        ]
        match = re.fullmatch(r"(.+?)-([0-9][^-]*-r[0-9]+)", packages[0]) if packages else None
        if inputs.product.arch == "arm64" and "runtime_source" in entry:
            pin = runtime_sources(inputs.product, lock, notices)[entry["runtime_source"]]
            if not match or match[2].rsplit("-r", 1)[0] != pin["version"]:
                raise ScriptFailure(f"{name}: runtime source version differs from the locked headers")
            if COPYLEFT.search(entry["license"]) and not any(
                notices["source_inputs"][key]["sha512"] == pin["sha512"] for key in entry.get("source_inputs", [])
            ):
                raise ScriptFailure(f"{name}: missing runtime source in the source archive")
            source = [f"{pin['url']} sha512:{pin['sha512']}"]
            entry = {**entry, "version": pin["version"], "source_by": "Built from source with scripts/build-pure-runtime.sh."}
            match = None
        components.append(Component(
            name=name,
            version=match[2] if match else entry["version"],
            license=entry["license"],
            declared_by=entry["declared_by"],
            files=entry["files"],
            texts=gather_texts(name, entry["texts"], inputs, lock, origins),
            source=source,
            source_by=entry.get("source_by", "The exact source and the Alpine recipe are in the source archive under inputs/." if entry.get("source_inputs") else ""),
            note=entry.get("note", ""),
            purl=f"pkg:apk/alpine/{match[1]}@{match[2]}?arch={linux_arch}" if match else "",
            directory=f"licenses/{name}",
            patches=entry.get("patches", []),
        ))
    return components


def crate_components(notices: JsonObject, inputs: Inputs, lock: JsonObject, origins: JsonObject) -> list[Component]:
    fallback = dict(notices["crate_texts"])
    locked = {(item["filename"], item["sha256"]): item for item in lock["adblock_inputs"].values()}
    components = []
    for record in read_json(inputs.metadata / "adblock.json")["crates"]:
        name, version = record["name"], record["version"]
        crate = inputs.downloads / f"{name}-{version}.crate"
        item = locked.get((crate.name, record["sha256"]))
        if item is None or digest(crate) != record["sha256"]:
            raise ScriptFailure(f"crate {crate.name} is not the locked input")
        texts = {}
        with tarfile.open(crate) as archive:
            for member in archive.getmembers():
                path = PurePosixPath(member.name)
                stream = archive.extractfile(member) if member.isfile() else None
                if stream is None or len(path.parts) != 2:
                    continue
                if path.name == "Cargo.toml":
                    declared = tomllib.loads(stream.read().decode())["package"]["license"].replace("/", " OR ")
                elif LEGAL_FILE.search(path.name):
                    texts[path.name] = stream.read()
        references = fallback.pop(name, None)
        if texts and references:
            raise ScriptFailure(f"crate {name} now carries its own licence text; drop its crate_texts entry")
        texts = texts or gather_texts(f"crate {name}", references or [], inputs, lock, origins)
        patch = record.get("patch")
        components.append(Component(
            name=name, version=version, license=declared, declared_by="Cargo.toml", files=["chrome"], texts=texts,
            source=[f"{item['url']} sha512:{item['sha512']}"],
            source_by="The crate is in the source archive under inputs/." + (f" This build modifies it with chromium-build/config/patches/adblock-crates/{patch}." if patch else ""),
            purl=f"pkg:cargo/{name}@{version}", directory=f"licenses/rust-crates/{name}-{version}",
        ))
    if fallback:
        raise ScriptFailure(f"crate_texts names crates {sorted(fallback)} that are not used")
    return components


def list_components(package: Path, inputs: Inputs, lock: JsonObject, origins: JsonObject) -> list[Component]:
    policy = read_json(inputs.root / "config/filter-lists.json")
    filters = inputs.source / SOURCE_FILTERS
    lists = filter_lists.check(filters, policy)
    if (package / STAGED_CATALOG).read_bytes() != (filters / filter_lists.CATALOG).read_bytes():
        raise ScriptFailure("the packaged filter catalog is not the one in the source tree; rebuild and stage again")
    components = []
    for name, catalog in sorted(lists.items()):
        entry = policy["lists"][name]
        upstream = [url for url in catalog["contentURL"] if url.startswith("https://")]
        components.append(Component(
            name=name, version=lock["adblock_inputs"]["adblock_filters"]["filename"], license=entry["license"],
            declared_by=f"the list header, which states {entry['states']!r}" if "states" in entry else entry["evidence"],
            files=["resources.pak", *(() if catalog.get("off") else ("resources/helium_adblock/engine/engine.bin",))],
            texts=gather_texts(f"filter list {name}", entry["texts"], inputs, lock, origins),
            source=[*upstream[:1], *([catalog["supportURL"]] if "supportURL" in catalog else [])],
            source_by=f"The list as shipped, with its authors' header, is adblock_filters/assets/filters/{name}.txt in the source archive.",
            note=catalog["title"], directory="licenses/filter-lists",
        ))
    return components


def applied_patches(inputs: Inputs) -> dict[str, list[tuple[str, str]]]:
    report = read_json(inputs.metadata / "patches.json")
    recorded: dict[str, set[str]] = {}
    for entry in [*report["entries"], *report["local_patches"], *(item for layer in report["source_layers"].values() for item in layer)]:
        entry = {**entry, **entry.get("record", {})}
        if entry.get("result", "applied") == "applied":
            recorded.setdefault(PurePosixPath(entry["name"]).name, set()).add(entry["sha256"])
    owned = {digest(path) for path in (inputs.root / "config/patches").rglob("*.patch")}
    patches: dict[str, list[tuple[str, str]]] = {}
    for path in sorted((inputs.metadata / "patches").rglob("*.patch")):
        layer = path.relative_to(inputs.metadata / "patches").parts[0]
        value = digest(path)
        if value not in recorded.get(path.name, set()):
            raise ScriptFailure(f"patch {layer}/{path.name} differs from the one the source was prepared with")
        if layer == "local" and value not in owned:
            raise ScriptFailure(f"patch {path.name} changed in the repository after the source was prepared")
        patches.setdefault(layer, []).append((path.name, value))
    if absent := sorted(set(recorded) - {name for layer in patches.values() for name, _ in layer}):
        raise ScriptFailure(f"applied patches {absent} are not kept in the build metadata")
    return patches


def chromium_credits(inputs: Inputs, out: Path) -> dict[str, bytes]:
    command = [sys.executable, str(inputs.source / "tools/licenses/licenses.py"), "credits", "--target-os", "linux"]
    with tempfile.TemporaryDirectory() as directory:
        pages = {}
        for name, extra in (("credits.html", []), ("credits-target.html", ["--gn-out-dir", str(out), "--gn-target", "//chrome:chrome"])):
            page = Path(directory) / name
            result = subprocess.run([*command, *extra, str(page)], cwd=inputs.source, capture_output=True, text=True, check=False)
            if result.returncode or not page.is_file():
                raise ScriptFailure(f"Chromium's licence tool failed:\n{result.stdout}{result.stderr}")
            pages[name] = page.read_bytes()
    if pages["credits.html"] != (out / "gen/components/resources/about_credits.html").read_bytes():
        raise ScriptFailure("the generated credits differ from the page built into the browser")
    return pages


def claims(package: Path, components: list[Component]) -> dict[str, list[Component]]:
    names = sorted(path.relative_to(package).as_posix() for path in package.rglob("*") if path.is_file())
    owners: dict[str, list[Component]] = {name: [] for name in names}
    for component in components:
        for pattern in component.files:
            matched = fnmatch.filter(names, pattern)
            if not matched:
                raise ScriptFailure(f"{component.name} claims {pattern}, which is not in the package")
            for name in matched:
                if component not in owners[name]:
                    owners[name].append(component)
    if unclaimed := [name for name, found in owners.items() if not found]:
        raise ScriptFailure(f"no component in the notices claims {unclaimed[:5]}")
    return owners


def describe(component: Component) -> str:
    lines = [
        f"{component.name} {component.version}",
        f"  Licence: {component.license} (stated by {component.declared_by})",
        f"  In: {', '.join(component.files)}",
        f"  Texts: {', '.join(f'{component.directory}/{name}' for name in sorted(component.texts))}",
        *(f"  Source: {source}" for source in component.source),
        *([f"  {component.source_by}"] if component.source_by else []),
        *([f"  {component.note}"] if component.note else []),
    ]
    return "\n".join(lines) + "\n"


def notices_text(title: str, groups: dict[str, list[Component]]) -> str:
    parts = [
        f"{title}\n\nThis package combines the components below. Each keeps its own licence; the texts are under licenses/.\n{STATEMENT} says where the source is.\n"
    ]
    for heading, components in groups.items():
        parts.append(f"{heading}\n{'=' * len(heading)}\n")
        parts.extend(describe(component) for component in components)
    return "\n".join(parts)


def source_statement(title: str, commit: str, source_archive: str, inputs: Inputs, lock: JsonObject, notices: JsonObject,
                     components: list[Component], patches: dict[str, list[tuple[str, str]]]) -> str:
    filters = lock["adblock_inputs"]["adblock_filters"]
    copyleft = [component for component in components if COPYLEFT.search(component.license)]
    replaceable = [component for component in components if "LGPL" in component.license and all(name.startswith("lib/") for name in component.files)]
    lines = [
        f"{title}: corresponding source", "",
        f"Built by {REPOSITORY}", f"  commit {commit}, profile {inputs.product.profile}; docs/linux.md there describes the build.", "",
        f"Source archive: {source_archive}",
        "  Published beside this package. package-manifest.json records its size and SHA-256. It holds:",
        "  chromium-build/    this repository at that commit: build scripts, patches and locks",
        "  inputs/            ungoogled-chromium, its portablelinux packaging, copium, the Alpine aports tree, the Rust crates,",
        "                     and the source and Alpine recipe of each bundled library under a copyleft licence",
        "  patches/           every patch applied to Chromium, in the form applied",
        "  adblock_filters/   the filter lists, scriptlets and catalog as built in",
        "  metadata/          the patch record and the GN arguments", "",
        "Chromium source",
        "  Not in the source archive. The build uses these two archives, which together are the Chromium release tree:",
        f"  {locked_input('chromium', lock)}",
        f"  {locked_input('linux_overlay', lock)}", "",
        "Filter list bundle",
        f"  {filters['url']} sha512:{filters['sha512']}",
        "  The build removes the lists named as excluded in config/filter-lists.json before use.", "",
        "Libraries a user can replace",
        *(f"  {component.name} {component.version} ({component.license}): {', '.join(component.files)} is a separate shared object that the browser loads from lib/." for component in replaceable), "",
        "Components under GPL, LGPL, AGPL or MPL terms", "",
        *(describe(component) for component in copyleft),
        "Other source inputs",
        *(f"  {locked_input(name, lock)}" for name in lock["source_inputs"] if name != "linux_overlay"),
        *(f"  {item['url']} sha512:{item['sha512']}" for item in notices["source_inputs"].values()), "",
        "Patches applied to Chromium, by origin, with SHA-256",
    ]
    for layer, entries in patches.items():
        lines += [f"  {layer}", *(f"    {value}  {name}" for name, value in entries)]
    return "\n".join(lines) + "\n"


def sbom(package: Path, archive_root: str, version: str, commit: str, created: datetime, components: list[Component], owners: dict[str, list[Component]]) -> JsonObject:
    def identifier(kind: str, *parts: str) -> str:
        return f"SPDXRef-{kind}-" + re.sub(r"[^A-Za-z0-9.-]+", "-", "-".join(parts)) + "-" + hashlib.sha256("\0".join(parts).encode()).hexdigest()[:8]

    files, sha1s, relationships, extracted = [], [], [], {}
    root = "SPDXRef-Package"
    ids = {id(component): identifier("Component", component.directory, component.name, component.version) for component in components}
    skipped = [f"./{archive_root}/{MANIFEST}", f"./{archive_root}/{SBOM_NAME}"]
    for path in sorted(entry for entry in package.rglob("*") if entry.is_file()):
        name = path.relative_to(package).as_posix()
        reference = identifier("File", name)
        sha1 = digest(path, "sha1")
        sha1s.append(sha1)
        files.append({
            "SPDXID": reference, "fileName": f"./{archive_root}/{name}",
            "checksums": [{"algorithm": "SHA1", "checksumValue": sha1}, {"algorithm": "SHA256", "checksumValue": digest(path)}],
            "licenseConcluded": "NOASSERTION", "licenseInfoInFiles": ["NOASSERTION"], "copyrightText": "NOASSERTION",
        })
        relationships.append({"spdxElementId": root, "relationshipType": "CONTAINS", "relatedSpdxElement": reference})
        relationships += [
            {"spdxElementId": reference, "relationshipType": "GENERATED_FROM", "relatedSpdxElement": ids[id(component)]}
            for component in owners.get(name, [])
        ]
    packages: list[JsonObject] = [{
        "SPDXID": root, "name": archive_root, "versionInfo": version, "supplier": "Organization: laputa-systems",
        "downloadLocation": f"git+{REPOSITORY}@{commit}", "filesAnalyzed": True,
        "packageVerificationCode": {
            "packageVerificationCodeValue": hashlib.sha1("".join(sorted(sha1s)).encode()).hexdigest(),
            "packageVerificationCodeExcludedFiles": skipped,
        },
        "licenseConcluded": "NOASSERTION", "licenseDeclared": "NOASSERTION", "licenseInfoFromFiles": ["NOASSERTION"], "copyrightText": "NOASSERTION",
    }]
    for component in components:
        for reference in LICENSE_REF.findall(component.license):
            extracted[reference] = b"\n".join(component.texts.values()).decode()
        packages.append({
            "SPDXID": ids[id(component)], "name": component.name, "versionInfo": component.version,
            "downloadLocation": component.source[0].partition(" ")[0] if component.source else "NOASSERTION", "filesAnalyzed": False,
            "licenseConcluded": "NOASSERTION", "licenseDeclared": component.license, "copyrightText": "NOASSERTION",
            **({"externalRefs": [{"referenceCategory": "PACKAGE-MANAGER", "referenceType": "purl", "referenceLocator": component.purl}]} if component.purl else {}),
        })
        relationships.append({"spdxElementId": root, "relationshipType": "CONTAINS", "relatedSpdxElement": ids[id(component)]})
    return {
        "spdxVersion": "SPDX-2.3", "dataLicense": "CC0-1.0", "SPDXID": "SPDXRef-DOCUMENT", "name": archive_root,
        "documentNamespace": f"{REPOSITORY}/sbom/{archive_root}/{commit}",
        "creationInfo": {"created": created.strftime("%Y-%m-%dT%H:%M:%SZ"), "creators": ["Organization: laputa-systems", "Tool: chromium-build-release_notices"]},
        "documentDescribes": [root], "packages": packages, "files": files, "relationships": relationships,
        **({"hasExtractedLicensingInfos": [{"licenseId": name, "extractedText": text} for name, text in sorted(extracted.items())]} if extracted else {}),
    }



def write_source_tree(directory: Path, package: Path, inputs: Inputs, lock: JsonObject, notices: JsonObject) -> None:
    with tarfile.open(inputs.producer_tree) as archive:
        archive.extractall(directory, filter="data")
    shutil.copytree(package / "licenses", directory / "licenses")
    for name in (NOTICES, STATEMENT):
        shutil.copy2(package / name, directory / name)
    downloads = directory / "inputs"
    downloads.mkdir()
    bundled = [item for name, item in lock["source_inputs"].items() if name != "linux_overlay"]
    bundled += [item for name, item in lock["adblock_inputs"].items() if name != "adblock_filters"]
    bundled += notices["source_inputs"].values()
    for item in bundled:
        path = inputs.downloads / item["filename"]
        if not path.is_file() or path.stat().st_size != item["size"] or digest(path, "sha512") != item["sha512"]:
            raise ScriptFailure(f"source input {path} is missing or changed; run fetch")
        shutil.copyfile(path, downloads / path.name)
    shutil.copytree(inputs.metadata / "patches", directory / "patches")
    shutil.copytree(inputs.source / SOURCE_FILTERS, directory / "adblock_filters")
    (directory / "metadata").mkdir()
    for name in ("patches.json", "adblock.json", f"{inputs.product.profile}.args.gn"):
        shutil.copyfile(inputs.metadata / name, directory / "metadata" / name)
    for path in directory.rglob("*"):
        if path.is_file():
            path.chmod(0o755 if path.stat().st_mode & 0o100 else 0o644)


def add_notices(package: Path, archive_root: str, notices_path: Path, inputs: Inputs,
                archive_source: Callable[[Path, str], Path]) -> JsonObject:
    """Add the notices to an otherwise finished package and return the manifest record of its source archive."""
    lock = read_json(inputs.product.inputs_lock)
    notices = read_json(notices_path)
    origins = read_json(inputs.root / "config/licenses/sources.json")
    commit, created = producer_identity(inputs)
    patches = applied_patches(inputs)
    known = [f"{layer}/{name}" for layer, entries in patches.items() for name, _ in entries]
    bundled = bundle_components(notices, inputs, lock, origins)
    if orphans := [name for name in known if not any(fnmatch.fnmatchcase(name, pattern) for component in bundled for pattern in component.patches)]:
        raise ScriptFailure(f"no component in the notices claims patches {orphans[:5]}")
    crates = crate_components(notices, inputs, lock, origins)
    lists = list_components(package, inputs, lock, origins)
    components = [*bundled, *crates, *lists]
    owners = claims(package, components)
    chromium = next(component for component in bundled if component.name == "chromium")
    chromium.texts |= chromium_credits(inputs, inputs.work / "out" / inputs.product.profile)

    for component in components:
        for name, data in component.texts.items():
            path = package / component.directory / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.read_bytes() != data:
                raise ScriptFailure(f"two licence texts would be written to {path.relative_to(package)}")
            path.write_bytes(data)
    title = archive_root
    source_root = f"{archive_root}.source"
    groups = {"Browser, libraries and data": bundled, "Rust crates of the ad blocker": crates, "Ad-block filter lists": lists}
    (package / NOTICES).write_text(notices_text(title, groups), encoding="utf-8")
    (package / STATEMENT).write_text(
        source_statement(title, commit, f"{source_root}.tar.xz", inputs, lock, notices, components, patches), encoding="utf-8")
    with tempfile.TemporaryDirectory(dir=package.parent) as directory:
        write_source_tree(Path(directory), package, inputs, lock, notices)
        archive = archive_source(Path(directory), source_root)
    document = sbom(package, archive_root, inputs.product.chromium_version, commit, created, components, owners)
    (package / SBOM_NAME).write_text(json.dumps(document, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"archive": archive.name, "size": archive.stat().st_size, "sha256": digest(archive), "commit": commit}

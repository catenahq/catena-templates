"""Renovate's rules for the catalog's image pins, compiled from each app's compose and block.

Renovate watches the images of an app's exposed services: its version service
(`versions.version_service`) and every service with a route, a published port or a
`vps.expose.tcp`/`vps.expose.udp` label. An image any exposed service runs is watched for
the whole app, since Renovate's docker-compose manager matches an image, not a service.
Every other image is internal, reachable only on the app's own network, and its rule
says `enabled: false`.

Per app, in catalog order: one rule that groups every image of the app under the app's
id and disables them, so each app moves in its own pull request; then, per watched image
in compose order, a rule that enables it with a `regex:` versioning that reads its tags
the way catena-admin `payload/engines/tagrule` does, and `allowedVersions` where the engine
filters the tag list; then, under a policy below major, a rule that disables the update
types the policy refuses. The group rule also names the packed `docker-compose.yml`, which
the render writes, so Renovate never moves it.

Each rule kind maps as the engine reads it:
- semver, no tag_pattern: the pin's suffix is locked (`stackupdate/upstream.go`
  variantPreservePattern);
- semver with a tag_pattern: the pattern filters, the suffix is ignored (ParseSemver);
- partial_line: X.Y with an optional patch, the pin's major locked;
- build_suffix: X.Y.Z-N or X.Y.Z.N, filtered by the tag_pattern when one is set;
- pattern: the tag_pattern with its groups named in `order`, fewer than three read as the
  last parts (the engine pads in front); a flat pattern maps when its groups are fixed-width
  digits, at most three, read as patch, build and revision.

A stop above the pin becomes `allowedVersions: "<=<stop>"`, written in the pin's tag form.
A watched image that cannot be mapped fails the generation, with every such image listed.
"""
from __future__ import annotations

import json
import re
from functools import cmp_to_key
from typing import Any

from . import pack, provenance
from .model import BLOCK_KEY, BLUEPRINTS, ROOT, _service_labels, compose_doc
from .versions import version_service

RULES_PATH = ROOT / "renovate" / "rules.json"
SCHEMA_URL = "https://docs.renovatebot.com/renovate-schema.json"
MANAGER = "docker-compose"
LABEL = "vps.auto-update"

# Policies from the most to the least restrictive, as the update engine ranks them
# (catena-admin payload/engines/stackupdate/policy.go).
POLICY_RANK = {"off": 0, "patch": 1, "minor": 2, "patch+minor": 2, "major": 3}
# The update types a policy below major refuses (policy.go allows: patch keeps the first
# two parts, minor the first).
REFUSED_TYPES = {"patch": ["major", "minor"], "minor": ["major"], "patch+minor": ["major"]}

# The images whose tag rule catena-admin keeps in its list for Catena's own images
# (payload/engines/tagrule/registry.go overrides), keyed as it normalizes an image.
ENGINE_LIST_IMAGES = frozenset({
    "library/postgres", "library/python", "healthchecks/healthchecks",
    "adorsys/keycloak-config-cli", "quay.io/phasetwo/phasetwo-keycloak",
    "quay.io/oauth2-proxy/oauth2-proxy",
})

PARTS = ("major", "minor", "patch", "build", "revision")
FLAT_PARTS = ("patch", "build", "revision")
SEMVER = r"^v?(?<major>\d+)\.(?<minor>\d+)\.(?<patch>\d+)"
_FULL_SEMVER = re.compile(r"v?\d+\.\d+\.\d+([.-][\w.-]+)?")
_SEMVER_SUFFIX = re.compile(r"v?\d+\.\d+\.\d+(.*)")
_BUILD_SUFFIX = re.compile(r"v?\d+\.\d+\.\d+[.-]\d+")
_PARTIAL_PIN = re.compile(r"(v?)(\d+)\.\d+(?:\.\d+)?(.*)")
_NUMBERS = re.compile(r"\d+(?:[._]\d+)*")
_FIXED_DIGITS = re.compile(r"\\d\{\d+\}")
_LABEL_DEFAULT = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*:?-([^}]*)\}")
# The characters Go's regexp.QuoteMeta escapes.
_META = frozenset("\\.+*?()|[]{}^$")


class RulesError(Exception):
    """A watched image Renovate cannot be told to read as the engine does."""


def quote_meta(text: str) -> str:
    """Text as a regex literal, escaping only regex metacharacters, as both RE2 readers
    (Go's and Renovate's) parse it."""
    return "".join("\\" + c if c in _META else c for c in text)


def python_regex(pattern: str) -> re.Pattern[str]:
    """A Renovate or RE2 pattern compiled by Python, whose named groups read `(?P<`."""
    return re.compile(re.sub(r"\(\?<(?=[A-Za-z_])", "(?P<", pattern))


def exposed_services(compose: dict[str, Any]) -> list[str]:
    """The services reachable from outside the app's network, in compose order: the version
    service, and each service with a route host, a published port or an expose label."""
    version = version_service(compose)
    out = []
    for name, spec in (compose.get("services") or {}).items():
        labels = _service_labels(spec)
        if (name == version or labels.get("vps.route.host", "").strip()
                or (isinstance(spec, dict) and spec.get("ports"))
                or labels.get("vps.expose.tcp", "").strip() or labels.get("vps.expose.udp", "").strip()):
            out.append(name)
    return out


def strictest(*policies: str | None) -> str | None:
    known = [p for p in policies if p]
    return min(known, key=POLICY_RANK.__getitem__) if known else None


def service_policy(name: str, spec: Any, block: dict[str, Any]) -> str:
    """The strictest of the service's vps.auto-update label, a variable read as its default,
    and the block's images.<service>.policy."""
    raw = _service_labels(spec).get(LABEL)
    if raw is None:
        raise RulesError(f"service {name} carries no {LABEL} label")
    found = _LABEL_DEFAULT.fullmatch(raw.strip())
    value = (found.group(1) if found else raw).strip().lower()
    if value not in POLICY_RANK:
        raise RulesError(f"service {name} labels {LABEL}={raw!r}, which reads as no policy")
    return strictest(value, ((block.get("images") or {}).get(name) or {}).get("policy"))


def split_image(ref: str) -> tuple[str, str | None]:
    """Renovate's dependency name of an image (as written, without its tag, digest or a
    leading `amd64/`, `arm64/` or `library/`, as Renovate's getDep names it) and its tag."""
    name = provenance.resolve_ref(ref).split("@", 1)[0]
    tag = None
    if name.rfind(":") > name.rfind("/"):
        name, tag = name[:name.rfind(":")], name[name.rfind(":") + 1:]
    for prefix in ("amd64/", "arm64/", "library/"):
        name = name.removeprefix(prefix)
    return name, tag


def image_source(dep: str) -> tuple[str, str]:
    """The registry and repository an image is listed from, as the engine derives them."""
    raw = dep.removeprefix("docker.io/")
    head, _, rest = raw.partition("/")
    if rest and ("." in head or ":" in head or head == "localhost"):
        return head, rest
    return "docker.io", raw if "/" in raw else f"library/{raw}"


def engine_key(dep: str) -> str:
    """The image as catena-admin's list keys it (tagrule NormalizeLookupKey)."""
    raw = dep.removeprefix("docker.io/")
    return raw if "/" in raw else f"library/{raw}"


def _capturing_groups(pattern: str) -> list[list[int]]:
    """[open, body start, close] of each capturing group, in group number order."""
    groups: list[list[int]] = []
    stack: list[int | None] = []
    i, in_class = 0, False
    while i < len(pattern):
        c = pattern[i]
        if c == "\\":
            i += 2
            continue
        if in_class:
            in_class = c != "]"
        elif c == "[":
            in_class = True
            j = i + 1 + pattern.startswith("^", i + 1)
            if pattern.startswith("]", j):
                i = j
        elif c == "(":
            named = pattern.startswith("(?P<", i) or (
                pattern.startswith("(?<", i) and not pattern.startswith(("(?<=", "(?<!"), i))
            if named or not pattern.startswith("(?", i):
                body = pattern.index(">", i) + 1 if named else i + 1
                groups.append([i, body, -1])
                stack.append(len(groups) - 1)
            else:
                stack.append(None)
        elif c == ")" and stack:
            index = stack.pop()
            if index is not None:
                groups[index][2] = i
        i += 1
    return groups


def pattern_versioning(rule: dict[str, Any]) -> str:
    """The tag_pattern with its groups named as the engine reads them (tagrule PatternParser)."""
    pattern = rule.get("tag_pattern") or ""
    groups = _capturing_groups(pattern)
    try:
        counted = python_regex(pattern).groups
    except re.error as exc:
        raise RulesError(f"tag_pattern {pattern!r} does not compile: {exc}") from exc
    if not groups or counted != len(groups) or any(g[2] < 0 for g in groups):
        raise RulesError(f"tag_pattern {pattern!r}: its capturing groups cannot be read")
    order = rule.get("order") or list(range(1, len(groups) + 1))
    if any(not 1 <= g <= len(groups) for g in order):
        raise RulesError(f"order {order} names a group tag_pattern {pattern!r} lacks")
    if rule.get("flat"):
        if len(order) > len(FLAT_PARTS) or not all(
                _FIXED_DIGITS.fullmatch(pattern[groups[g - 1][1]:groups[g - 1][2]]) for g in order):
            raise RulesError("a flat tag_pattern maps only with at most three groups of fixed-width digits")
        names = dict(zip(order, FLAT_PARTS))
    else:
        if len(order) > len(PARTS):
            raise RulesError(f"tag_pattern reads {len(order)} parts; Renovate reads at most {len(PARTS)}")
        names = dict(zip(order, PARTS[max(0, 3 - len(order)):]))
    out = pattern
    for number in range(len(groups), 0, -1):
        start, body, _ = groups[number - 1]
        head = f"(?<{names[number]}>" if number in names else "(?:"
        out = out[:start] + head + out[body:]
    return f"^(?:{out})$"


def translate(dep: str, tag: str, rule: dict[str, Any] | None) -> dict[str, str]:
    """The versioning, allowedVersions, overridePackageName and, for GitHub releases, the
    datasource and extractVersion that make Renovate read the image's tags as the engine does."""
    rule = rule or {"kind": "semver"}
    kind = rule["kind"]
    if rule.get("feed"):
        raise RulesError(f"its candidate is read from a release compose (feed: {rule['feed']})")
    if rule.get("migrate_from") and python_regex(rule["migrate_from"]).fullmatch(tag):
        raise RulesError(f"the pin {tag} is on the tag scheme migrate_from leaves; a person moves it once")
    out: dict[str, str] = {}
    registry, repo = image_source(dep)
    want = (rule.get("registry") or registry, rule.get("repo") or repo)
    if want[0] == "github":
        prefix = rule.get("tag_prefix")
        if not prefix:
            raise RulesError("its tags are read from GitHub releases, which map only with a tag_prefix")
        out["overrideDatasource"] = "github-releases"
        out["overridePackageName"] = want[1]
        out["extractVersion"] = f"^{quote_meta(prefix)}(?<version>.+)$"
    elif want != (registry, repo):
        out["overridePackageName"] = want[1] if want[0] == "docker.io" else f"{want[0]}/{want[1]}"
    tag_pattern = rule.get("tag_pattern")
    if kind == "pattern":
        out["versioning"] = pattern_versioning(rule)
    elif kind == "semver":
        if not _FULL_SEMVER.fullmatch(tag):
            raise RulesError(f"the pin {tag} is not a full X.Y.Z version")
        if tag_pattern:
            out["versioning"] = SEMVER + r"(?:[.-][\w.-]+)?$"
            out["allowedVersions"] = f"/^(?:{tag_pattern})$/"
        else:
            out["versioning"] = SEMVER + quote_meta(_SEMVER_SUFFIX.fullmatch(tag).group(1)) + "$"
    elif kind == "build_suffix":
        if not _BUILD_SUFFIX.fullmatch(tag):
            raise RulesError(f"the pin {tag} is not X.Y.Z-N")
        out["versioning"] = SEMVER + r"[.-](?<build>\d+)$"
        if tag_pattern:
            out["allowedVersions"] = f"/^(?:{tag_pattern})$/"
    elif kind == "partial_line":
        pin = _PARTIAL_PIN.fullmatch(tag)
        if not pin:
            raise RulesError(f"the pin {tag} is not X.Y")
        rest = quote_meta(pin.group(3))
        out["versioning"] = r"^v?(?<major>\d+)\.(?<minor>\d+)(?:\.(?<patch>\d+))?" + rest + "$"
        out["allowedVersions"] = f"/^{'v?' if pin.group(1) else ''}{pin.group(2)}" + r"\.\d+(?:\.\d+)?" + rest + "$/"
    else:
        raise RulesError(f"rule kind {kind!r} has no mapping")
    if not python_regex(out["versioning"].removeprefix("regex:")).fullmatch(tag):
        raise RulesError(f"the pin {tag} does not read under {out['versioning']}")
    out["versioning"] = "regex:" + out["versioning"]
    return out


def release(versioning: str, tag: str) -> list[int] | None:
    """The version Renovate's regex versioning reads from a tag: major, minor and patch (0
    when absent), then build when matched and revision with it."""
    found = python_regex(versioning.removeprefix("regex:")).fullmatch(tag)
    if not found:
        return None
    parts = found.groupdict()
    out = [int(parts.get(p) or 0) for p in PARTS[:3]]
    if parts.get("build"):
        out.append(int(parts["build"]))
        if parts.get("revision"):
            out.append(int(parts["revision"]))
    return out


def compare(a: list[int], b: list[int]) -> int:
    """Renovate's order of two releases: missing trailing parts compare as 0."""
    width = max(len(a), len(b))
    a, b = a + [0] * (width - len(a)), b + [0] * (width - len(b))
    return (a > b) - (a < b)


def stop_form(tag: str, stop: str) -> str:
    """The stop in the pin's tag form: the pin's text before and after its numbers, where the
    stop has none of its own (`2.25.3` against `v2.26.2` is `v2.25.3`)."""
    core, numbers = _NUMBERS.search(tag), _NUMBERS.search(stop)
    if not core or not numbers:
        return stop
    prefix = stop[:numbers.start()] or tag[:core.start()]
    suffix = stop[numbers.end():] or tag[core.end():]
    return prefix + numbers.group(0) + suffix


def stop_limit(fields: dict[str, str], tag: str, stops: list[str]) -> str | None:
    """`<=<stop>` for the lowest stop above the pin, the stop in the pin's tag form."""
    versioning = fields["versioning"]
    pin = release(versioning, tag)
    above = []
    for stop in stops:
        form = next((f for f in (stop_form(tag, stop), stop) if release(versioning, f) is not None), None)
        if form is None:
            raise RulesError(f"the stop {stop} does not read under {versioning}")
        if compare(release(versioning, form), pin) > 0:
            above.append(form)
    if not above:
        return None
    if "allowedVersions" in fields:
        raise RulesError(f"a stop above the pin beside allowedVersions {fields['allowedVersions']}")
    lowest = min(above, key=cmp_to_key(lambda a, b: compare(release(versioning, a), release(versioning, b))))
    return f"<={lowest}"


def image_rules(file: str, dep: str, runs: list[tuple[str, str | None]],
                compose: dict[str, Any]) -> list[dict[str, Any]]:
    """The rules of one watched image: enable and read it, then hold what its policy refuses."""
    services = compose.get("services") or {}
    block = compose.get(BLOCK_KEY) or {}
    names = [name for name, _ in runs]
    tags = sorted({tag or "" for _, tag in runs})
    if len(tags) > 1:
        raise RulesError(f"the app pins it at {', '.join(tags)}; one rule cannot tell them apart")
    tag = tags[0]
    if not tag:
        raise RulesError("the pin names no tag")
    images = block.get("images") or {}
    rule = next((images[n]["rule"] for n in names if (images.get(n) or {}).get("rule")), None)
    if rule is None and engine_key(dep) in ENGINE_LIST_IMAGES:
        raise RulesError("its tag rule is only in catena-admin's list for Catena's own images "
                         "(tagrule/registry.go); the app's block takes it in images.<service>.rule")
    fields = translate(dep, tag, rule)
    policy = strictest(*(service_policy(n, services[n], block) for n in names))
    stops = list((rule or {}).get("stops") or [])
    if version_service(compose) in names:
        stops += block.get("stops") or []
    limit = stop_limit(fields, tag, stops)
    if limit:
        fields["allowedVersions"] = limit
    match = {"matchManagers": [MANAGER], "matchFileNames": [file], "matchDepNames": [dep]}
    out = [{**match, "enabled": policy != "off", **fields}]
    if policy in REFUSED_TYPES:
        out.append({**match, "matchUpdateTypes": REFUSED_TYPES[policy], "enabled": False})
    return out


def app_rules(app_id: str, compose: dict[str, Any], neat: bool = True) -> tuple[list[dict[str, Any]], list[str]]:
    """The app's rules and the watched images that cannot be mapped, one line each. `neat`
    says the app is held as neat files, so Renovate edits its services.yml."""
    folder = f"{BLUEPRINTS.name}/{app_id}"
    packed = f"{folder}/{pack.COMPOSE}"
    file = f"{folder}/{pack.SERVICES}" if neat else packed
    rules: list[dict[str, Any]] = [{"matchManagers": [MANAGER], "matchFileNames": list(dict.fromkeys([file, packed])),
                                    "groupName": app_id, "enabled": False}]
    images: dict[str, list[tuple[str, str | None]]] = {}
    for name, spec in (compose.get("services") or {}).items():
        if isinstance(spec, dict) and spec.get("image"):
            dep, tag = split_image(str(spec["image"]))
            images.setdefault(dep, []).append((name, tag))
    exposed = set(exposed_services(compose))
    problems = []
    for dep, runs in images.items():
        names = [name for name, _ in runs]
        if not exposed.intersection(names):
            continue
        try:
            rules.extend(image_rules(file, dep, runs, compose))
        except RulesError as exc:
            problems.append(f"{folder}: {dep} ({', '.join(names)}): {exc}")
    return rules, problems


def catalog_rules(entries: list[Any]) -> dict[str, Any]:
    """The rules file of the catalog, apps in catalog order; RulesError lists every
    watched image that cannot be mapped."""
    rules: list[dict[str, Any]] = []
    problems: list[str] = []
    for entry in entries:
        found, failed = app_rules(entry.slug, compose_doc(entry.compose_path),
                                  (entry.app_dir / pack.SERVICES).is_file())
        rules += found
        problems += failed
    if problems:
        raise RulesError("\n".join(f"  {p}" for p in problems))
    return {"$schema": SCHEMA_URL, "packageRules": rules}


def rules_text(doc: dict[str, Any]) -> str:
    return json.dumps(doc, indent=2) + "\n"


def write_rules(entries: list[Any]) -> None:
    """Write the catalog's rules to renovate/rules.json in the tree TEMPLATES_ROOT names."""
    text = rules_text(catalog_rules(entries))
    RULES_PATH.parent.mkdir(exist_ok=True)
    RULES_PATH.write_text(text, encoding="utf-8")

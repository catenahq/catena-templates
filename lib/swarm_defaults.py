"""The swarm settings every service of the catalog repeats, filled in on pack and cut on unpack.

A service of `services.yml` may leave out a key whose value is the default; pack writes it
into the packed compose, and unpack leaves it out again. The defaults:

  deploy.restart_policy   {condition: any}, on every service
  deploy.placement        {constraints: [node.labels.catena.role==data]}, on a service that
                          mounts a named volume or a host path
  cap_drop                [NET_RAW], on a service that carries a `vps.route.host` label

A key that is written, with any value, is kept as it is. The edit is on the text, so every
comment stays where it is: a missing `deploy` is written after `image`, a missing key of
`deploy` after its last key, a missing `cap_drop` after `labels` (or after the last key).
"""
from __future__ import annotations

import yaml

CONSTRAINT = "node.labels.catena.role==data"
CAP_DROP = ["NET_RAW"]
ROUTE_LABEL = "vps.route.host"


def _plain(node: yaml.Node):
    """The Python value of a node that holds only scalars, or None when it holds more."""
    try:
        return yaml.safe_load(yaml.serialize(node)) if not isinstance(node, yaml.ScalarNode) else node.value
    except yaml.YAMLError:
        return None


def _get(mapping: yaml.MappingNode, name: str):
    """(key node, value node) of `name` in a mapping node, or None."""
    for key, value in mapping.value:
        if isinstance(key, yaml.ScalarNode) and key.value == name:
            return key, value
    return None


def _last_line(node: yaml.Node, lines: list[str]) -> int:
    """The index of the last line holding text of `node`."""
    if isinstance(node, yaml.MappingNode) and node.flow_style is not True and node.value:
        key, value = node.value[-1]
        if isinstance(value, yaml.ScalarNode) and value.value == "" and value.style is None:
            return max(_last_line(key, lines), value.start_mark.line)
        return _last_line(value, lines)
    if isinstance(node, yaml.SequenceNode) and node.flow_style is not True and node.value:
        return _last_line(node.value[-1], lines)
    if isinstance(node, yaml.ScalarNode) and node.style in ("|", ">"):
        end = node.end_mark.line - 1
        while end > node.start_mark.line and not lines[end].strip():
            end -= 1
        return end
    return node.end_mark.line if node.end_mark.column else node.end_mark.line - 1


def _mounts(volumes: yaml.Node | None) -> bool:
    if not isinstance(volumes, yaml.SequenceNode):
        return False
    for item in volumes.value:
        value = _plain(item)
        if isinstance(value, str) and ":" in value:
            return True
        if isinstance(value, dict) and value.get("type") in ("volume", "bind") and value.get("source"):
            return True
    return False


def _routed(labels: yaml.Node | None) -> bool:
    value = _plain(labels) if labels is not None else None
    if isinstance(value, dict):
        return ROUTE_LABEL in value
    if isinstance(value, list):
        return any(str(item).split("=", 1)[0] == ROUTE_LABEL for item in value)
    return False


def _services(text: str, lines: list[str]):
    root = yaml.compose(text)
    if not isinstance(root, yaml.MappingNode):
        return
    found = _get(root, "services")
    if found and isinstance(found[1], yaml.MappingNode) and found[1].flow_style is not True:
        for _, service in found[1].value:
            if isinstance(service, yaml.MappingNode) and service.flow_style is not True and service.value:
                yield service


def _restart_lines(indent: int) -> list[str]:
    return [" " * indent + "restart_policy:", " " * (indent + 2) + "condition: any"]


def _placement_lines(indent: int) -> list[str]:
    return [" " * indent + "placement:", " " * (indent + 2) + "constraints:", " " * (indent + 4) + f"- {CONSTRAINT}"]


def fill(text: str) -> str:
    """`text`, the services of an app, with each missing default written in."""
    lines = text.split("\n")
    inserts: list[tuple[int, int, list[str]]] = []
    order = 0
    for service in _services(text, lines):
        indent = service.value[0][0].start_mark.column
        volumes = _get(service, "volumes")
        wants_placement = _mounts(volumes[1] if volumes else None)
        labels = _get(service, "labels")
        routed = _routed(labels[1] if labels else None)
        deploy = _get(service, "deploy")
        new: list[tuple[int, list[str]]] = []
        if deploy is None:
            image = _get(service, "image")
            at = _last_line(image[1], lines) if image else service.value[0][0].start_mark.line - 1
            body = [" " * indent + "deploy:"] + _restart_lines(indent + 2)
            if wants_placement:
                body += _placement_lines(indent + 2)
            new.append((at, body))
        elif isinstance(deploy[1], yaml.MappingNode) and deploy[1].flow_style is not True and deploy[1].value:
            node = deploy[1]
            inner = node.value[0][0].start_mark.column
            at = _last_line(node, lines)
            body = []
            if _get(node, "restart_policy") is None:
                body += _restart_lines(inner)
            placement = _get(node, "placement")
            if wants_placement and placement is None:
                body += _placement_lines(inner)
            elif wants_placement and isinstance(placement[1], yaml.MappingNode) \
                    and placement[1].flow_style is not True and placement[1].value \
                    and _get(placement[1], "constraints") is None:
                sub = placement[1].value[0][0].start_mark.column
                new.append((_last_line(placement[1], lines),
                            [" " * sub + "constraints:", " " * (sub + 2) + f"- {CONSTRAINT}"]))
            if body:
                new.append((at, body))
        if routed and _get(service, "cap_drop") is None:
            at = _last_line(labels[1], lines)
            new.append((at, [" " * indent + "cap_drop:", " " * (indent + 2) + f"- {CAP_DROP[0]}"]))
        for at, body in new:
            order += 1
            inserts.append((at, order, body))
    for at, _, body in sorted(inserts, reverse=True):
        lines[at + 1:at + 1] = body
    return "\n".join(lines)


def _span(node_key: yaml.Node, node: yaml.Node, lines: list[str]) -> range:
    return range(node_key.start_mark.line, _last_line(node, lines) + 1)


def _candidates(text: str, lines: list[str]) -> list[set[int]]:
    """The line sets that can go: each key whose value is a default and that no comment
    introduces, and the whole `deploy` of a service whose every key is one."""
    found: list[set[int]] = []

    def span(key: yaml.Node, value: yaml.Node) -> set[int] | None:
        first = key.start_mark.line
        if first and lines[first - 1].lstrip().startswith("#"):
            return None
        return set(_span(key, value, lines))

    for service in _services(text, lines):
        volumes = _get(service, "volumes")
        mounts = _mounts(volumes[1] if volumes else None)
        labels = _get(service, "labels")
        routed = _routed(labels[1] if labels else None)
        cap = _get(service, "cap_drop")
        if routed and cap and _plain(cap[1]) == CAP_DROP:
            found.append(span(*cap))
        deploy = _get(service, "deploy")
        if not deploy or not isinstance(deploy[1], yaml.MappingNode) or deploy[1].flow_style is True:
            continue
        gone = []
        restart = _get(deploy[1], "restart_policy")
        if restart and _plain(restart[1]) == {"condition": "any"}:
            gone.append(restart)
        placement = _get(deploy[1], "placement")
        if mounts and placement and _plain(placement[1]) == {"constraints": [CONSTRAINT]}:
            gone.append(placement)
        if gone and len(gone) == len(deploy[1].value):
            found.append(span(*deploy))
        found += [span(key, value) for key, value in gone]
    return [one for one in found if one]


def strip(text: str) -> str:
    """`text` with each key whose value is a default left out, as far as `fill` writes it
    back at the same place; a `deploy` left with no key goes."""
    lines = text.split("\n")
    drop: set[int] = set()
    want = fill(text)
    for one in _candidates(text, lines):
        trial = drop | one
        shorter = "\n".join(line for i, line in enumerate(lines) if i not in trial)
        try:
            if fill(shorter) == want:
                drop = trial
        except yaml.YAMLError:
            continue
    return "\n".join(line for i, line in enumerate(lines) if i not in drop)

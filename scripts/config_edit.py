#!/usr/bin/env python3
"""Read and write engine.yaml for wizard and CLI tooling."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from scripts.stacks import DEFAULT_STACK, get_stack, resolve_stack

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENGINE_PATH = PROJECT_ROOT / "engine.yaml"

# Default branch of the kit repositories. The engine clones this unless engine.yaml says otherwise.
DEFAULT_KIT_BRANCH = "master"

# Kits the engine can discover. orchestrate=True means the wizard may clone the
# repo as a sibling and run wizard.sh. Kits stay standalone-deployable on their own.
KIT_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "name": "kanidm",
        "dirname": "kanidm-easy-deploy",
        "repo": "https://github.com/opencomp-eu/kanidm-easy-deploy.git",
        "fragment": ".kanidm-easy-deploy/integration/caddy.caddy",
        "label": "Kanidm",
        "orchestrate": True,
        "branch": DEFAULT_KIT_BRANCH,
    },
    {
        "name": "opencloud",
        "dirname": "opencloud-easy-deploy",
        "repo": "https://github.com/opencomp-eu/opencloud-easy-deploy.git",
        "fragment": ".opencloud-easy-deploy/integration/caddy.caddy",
        "label": "OpenCloud",
        "orchestrate": True,
        "branch": DEFAULT_KIT_BRANCH,
    },
    {
        "name": "matrix",
        "dirname": "matrix-easy-deploy",
        "repo": "https://github.com/opencomp-eu/matrix-easy-deploy.git",
        "fragment": ".matrix-easy-deploy/integration/caddy.caddy",
        "label": "Matrix",
        "orchestrate": True,
        "branch": DEFAULT_KIT_BRANCH,
    },
    {
        "name": "stalwart",
        "dirname": "stalwart-easy-deploy",
        "repo": "https://github.com/opencomp-eu/stalwart-easy-deploy.git",
        "fragment": ".stalwart-easy-deploy/integration/caddy.caddy",
        "label": "Stalwart",
        "orchestrate": True,
        "branch": DEFAULT_KIT_BRANCH,
    },
    {
        "name": "nextcloud",
        "dirname": "nextcloud-easy-deploy",
        "repo": "https://github.com/opencomp-eu/nextcloud-easy-deploy.git",
        "fragment": ".nextcloud-easy-deploy/integration/caddy.caddy",
        "label": "Nextcloud",
        "orchestrate": True,
        "branch": DEFAULT_KIT_BRANCH,
    },
    {
        "name": "headscale",
        "dirname": "headscale-easy-deploy",
        "repo": "https://github.com/opencomp-eu/headscale-easy-deploy.git",
        "fragment": ".headscale-easy-deploy/integration/caddy.caddy",
        "label": "Headscale",
        "orchestrate": True,
        "branch": DEFAULT_KIT_BRANCH,
    },
)

WIZARD_NAME = "wizard.sh"
APPLY_NAME = "apply.sh"
DEPLOY_NAME = "deploy.yaml"
# Exact kit commits for this engine revision. When present, kits are checked out
# at these commits instead of the tip of their branch.
KIT_LOCK_NAME = "kits.lock.yaml"


def catalog_by_name(name: str) -> dict[str, Any]:
    for kit in KIT_CATALOG:
        if kit["name"] == name:
            return kit
    raise KeyError(f"unknown kit {name!r}")


def kit_dest(engine_root: Path, dirname: str) -> Path:
    return (engine_root.parent / dirname).resolve()


def normalize_branch(raw: str) -> str:
    branch = (raw or "").strip()
    if not branch or branch.startswith("-") or ".." in branch or any(ch.isspace() for ch in branch):
        raise ValueError(f"invalid git branch {raw!r}")
    return branch


def normalize_commit(raw: str) -> str:
    commit = (raw or "").strip().lower()
    if len(commit) != 40 or any(ch not in "0123456789abcdef" for ch in commit):
        raise ValueError(f"invalid git commit {raw!r} (expected a full 40-character SHA)")
    return commit


def load_kit_commits(engine_root: Path) -> dict[str, str]:
    path = engine_root / KIT_LOCK_NAME
    if not path.is_file():
        return {}
    kits = load_yaml(path).get("kits") or {}
    if not isinstance(kits, dict):
        raise ValueError(f"{path}: kits must be a mapping")
    known = {kit["name"] for kit in KIT_CATALOG}
    commits: dict[str, str] = {}
    for name, raw in kits.items():
        if name not in known:
            raise ValueError(f"{path}: unknown kit {name!r}")
        commits[str(name)] = normalize_commit(str(raw))
    return commits


def pin_kits(engine_root: Path, *, branch: str | None = None) -> dict[str, str]:
    """Write kits.lock.yaml with the current tip of each catalog kit's branch."""
    commits: dict[str, str] = {}
    for kit in KIT_CATALOG:
        ref = normalize_branch(branch or str(kit.get("branch") or DEFAULT_KIT_BRANCH))
        result = subprocess.run(
            ["git", "ls-remote", "--exit-code", str(kit["repo"]), f"refs/heads/{ref}"],
            capture_output=True,
            text=True,
            env=_git_env(),
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "git ls-remote failed").strip()
            raise RuntimeError(f"cannot resolve {kit['name']} {ref}: {detail}")
        commits[kit["name"]] = normalize_commit(result.stdout.split()[0])
    save_yaml(engine_root / KIT_LOCK_NAME, {"kits": commits})
    return commits


def load_kit_branch(engine_root: Path, engine_path: Path | None = None) -> str:
    path = engine_path if engine_path is not None else engine_root / "engine.yaml"
    if path.is_file():
        engine = load_yaml(path).get("engine") or {}
        if isinstance(engine, dict):
            raw = str(engine.get("kit_branch") or "").strip()
            if raw:
                return normalize_branch(raw)
    return DEFAULT_KIT_BRANCH


def set_engine_kit_branch(engine_yaml: Path, branch: str) -> None:
    """Set engine.kit_branch without rewriting the rest of the operator file."""
    branch = normalize_branch(branch)
    if not engine_yaml.is_file():
        raise FileNotFoundError(
            f"Missing {engine_yaml.name}. Copy engine.yaml.example to engine.yaml before switching branches."
        )
    text = engine_yaml.read_text(encoding="utf-8")
    rendered = json.dumps(branch)
    pattern = re.compile(r"^([ \t]*)kit_branch:[ \t]*.*$", re.MULTILINE)
    if pattern.search(text):
        updated = pattern.sub(
            lambda match: f"{match.group(1)}kit_branch: {rendered}",
            text,
            count=1,
        )
    else:
        engine_line = re.compile(r"^engine:[ \t]*(?:#.*)?$", re.MULTILINE)
        match = engine_line.search(text)
        if match is None:
            raise ValueError(f"{engine_yaml}: no engine: block to set kit_branch in")
        insert_at = match.end()
        if insert_at < len(text) and text[insert_at] == "\n":
            insert_at += 1
        updated = text[:insert_at] + f"  kit_branch: {rendered}\n" + text[insert_at:]
    if updated != text:
        engine_yaml.write_text(updated, encoding="utf-8")


def load_yaml(path: Path) -> dict:
    with path.open() as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: root must be a mapping")
    return data


def save_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as handle:
        yaml.safe_dump(data, handle, default_flow_style=False, sort_keys=False)


def load_or_init(path: Path, example: Path | None = None) -> dict:
    if path.exists():
        return load_yaml(path)
    example_path = example if example is not None else PROJECT_ROOT / "engine.yaml.example"
    if example_path.is_file():
        return load_yaml(example_path)
    return {}


def kit_is_present(kit_path: Path) -> bool:
    return (kit_path / APPLY_NAME).is_file() or (kit_path / WIZARD_NAME).is_file()


def describe_kit(kit: dict[str, Any], engine_root: Path) -> dict[str, Any]:
    """Layout for one catalog entry, whether or not it is cloned yet."""
    kit_path = kit_dest(engine_root, kit["dirname"])
    present = kit_is_present(kit_path)
    return {
        "name": kit["name"],
        "label": kit["label"],
        "dirname": kit["dirname"],
        "fragment": kit["fragment"],
        "repo": kit["repo"],
        "branch": str(kit.get("branch") or DEFAULT_KIT_BRANCH),
        "orchestrate": bool(kit.get("orchestrate")),
        "path": kit_path,
        "rel_path": os.path.relpath(kit_path, engine_root),
        "found": present,
        "has_deploy": (kit_path / DEPLOY_NAME).is_file(),
        "has_wizard": (kit_path / WIZARD_NAME).is_file(),
    }


def describe_catalog(engine_root: Path = PROJECT_ROOT) -> list[dict[str, Any]]:
    return [describe_kit(kit, engine_root) for kit in KIT_CATALOG]


def discover_kits(engine_root: Path = PROJECT_ROOT) -> list[dict[str, Any]]:
    """Sibling kit checkouts that already exist next to the engine repo."""
    return [item for item in describe_catalog(engine_root) if item["found"]]


def current_stack_name(engine_root: Path = PROJECT_ROOT) -> str:
    """The deployment path engine.yaml runs today, or the default for a new install."""
    path = engine_root / "engine.yaml"
    try:
        config = load_yaml(path) if path.is_file() else {}
        services = config.get("services") if isinstance(config.get("services"), dict) else {}
        enabled = [
            name for name, entry in services.items() if isinstance(entry, dict) and entry.get("enabled")
        ]
        return resolve_stack(config, enabled).name
    except (OSError, ValueError, yaml.YAMLError):
        return DEFAULT_STACK


def emit_wizard_discover(engine_root: Path = PROJECT_ROOT) -> str:
    """Bash-eval-safe KEY=value lines for wizard.sh (includes uncloned kits)."""
    lines = [
        f"KIT_BRANCH_DEFAULT={shlex.quote(load_kit_branch(engine_root))}",
        f"CURRENT_STACK={shlex.quote(current_stack_name(engine_root))}",
    ]
    for item in describe_catalog(engine_root):
        name = item["name"].upper()
        lines.append(f"{name}_FOUND={'y' if item['found'] else 'n'}")
        lines.append(f"{name}_PATH={shlex.quote(item['rel_path'])}")
        lines.append(f"{name}_HAS_DEPLOY={'y' if item['has_deploy'] else 'n'}")
        lines.append(f"{name}_HAS_WIZARD={'y' if item['has_wizard'] else 'n'}")
        lines.append(f"{name}_REPO={shlex.quote(item['repo'])}")
        lines.append(f"{name}_BRANCH={shlex.quote(item['branch'])}")
        lines.append(f"{name}_ORCHESTRATE={'y' if item['orchestrate'] else 'n'}")
    return "\n".join(lines) + "\n"


def clone_kit(
    repo: str, dest: Path, *, branch: str | None = None, commit: str | None = None
) -> str:
    """Clone or update a kit checkout. Returns 'cloned', 'updated', 'already up to date', or 'exists'."""
    if kit_is_present(dest):
        if branch or commit:
            return update_kit(dest, branch=branch or DEFAULT_KIT_BRANCH, commit=commit)
        return "exists"
    if dest.exists() and any(dest.iterdir()):
        raise FileExistsError(
            f"{dest} exists but is not an Easy Deploy kit (missing {WIZARD_NAME} / {APPLY_NAME})"
        )
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["git", "clone", "--recurse-submodules"]
    if branch:
        cmd.extend(["--branch", normalize_branch(branch)])
    cmd.extend([repo, str(dest)])
    subprocess.run(cmd, check=True, env=_git_env())
    if commit:
        _checkout_commit(dest, commit)
    if not kit_is_present(dest):
        raise RuntimeError(f"cloned {repo} to {dest} but {WIZARD_NAME} / {APPLY_NAME} are missing")
    return "cloned"


def prepare_origin_branch(dest: Path, branch: str) -> None:
    """Fetch origin/<branch>. Refuse when it is missing or the local branch has unpushed commits."""
    branch = normalize_branch(branch)
    fetched = subprocess.run(
        ["git", "-C", str(dest), "fetch", "-q", "origin", branch],
        capture_output=True,
        text=True,
        env=_git_env(),
    )
    if fetched.returncode != 0:
        detail = (fetched.stderr or fetched.stdout or "git fetch failed").strip()
        if "couldn't find remote ref" in detail:
            raise RuntimeError(
                f"{dest.name} has no branch {branch} on origin. "
                "Push it on this repo before checking it out here."
            )
        raise RuntimeError(f"git fetch origin {branch} failed in {dest}:\n{detail}")
    local = subprocess.run(
        ["git", "-C", str(dest), "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
        capture_output=True,
        env=_git_env(),
    )
    if local.returncode == 0:
        ahead = subprocess.run(
            ["git", "-C", str(dest), "rev-list", "--count", f"origin/{branch}..{branch}"],
            capture_output=True,
            text=True,
            env=_git_env(),
            check=True,
        )
        count = int((ahead.stdout or "0").strip() or "0")
        if count:
            raise RuntimeError(
                f"{dest.name} branch {branch} is {count} commit(s) ahead of origin/{branch}. "
                "Push them, or remove them, before updating."
            )


def checkout_origin_branch(dest: Path, branch: str) -> None:
    """Fetch origin/<branch> and check it out. Refuse to drop commits that are not on origin."""
    branch = normalize_branch(branch)
    prepare_origin_branch(dest, branch)
    _run_git(dest, "checkout", "-q", "-B", branch, f"origin/{branch}")


def update_kit(dest: Path, *, branch: str, commit: str | None = None) -> str:
    """Fetch origin and check out branch (or the pinned commit) in an existing kit clone."""
    from scripts.progress import git_short_head

    branch = normalize_branch(branch)
    if not (dest / ".git").exists():
        return "exists"
    old_sha = git_short_head(dest)
    if commit:
        _run_git(dest, "fetch", "-q", "origin")
        _checkout_commit(dest, commit)
    else:
        checkout_origin_branch(dest, branch)
        _run_git(dest, "submodule", "update", "--init", "--recursive", "--quiet")
    new_sha = git_short_head(dest)
    if old_sha and new_sha and old_sha == new_sha:
        return "already up to date"
    return "updated"


def _checkout_commit(dest: Path, commit: str) -> None:
    commit = normalize_commit(commit)
    has_commit = subprocess.run(
        ["git", "-C", str(dest), "cat-file", "-e", f"{commit}^{{commit}}"],
        capture_output=True,
        env=_git_env(),
    )
    if has_commit.returncode != 0:
        _run_git(dest, "fetch", "-q", "origin", commit)
    _run_git(dest, "checkout", "-q", "--detach", commit)
    _run_git(dest, "submodule", "update", "--init", "--recursive", "--quiet")
    head = _run_git(dest, "rev-parse", "HEAD").stdout.strip()
    if head != commit:
        raise RuntimeError(f"{dest} is at {head}, expected pinned commit {commit}")


def _git_env() -> dict[str, str]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _run_git(dest: Path, *args: str) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["git", "-C", str(dest), *args],
        capture_output=True,
        text=True,
        env=_git_env(),
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "git command failed").strip()
        raise RuntimeError(f"git {' '.join(args)} failed in {dest}:\n{detail}")
    return result


def clone_named_kit(
    name: str,
    engine_root: Path = PROJECT_ROOT,
    *,
    branch: str | None = None,
) -> str:
    kit = catalog_by_name(name)
    dest = kit_dest(engine_root, kit["dirname"])
    chosen = branch if branch is not None else kit.get("branch") or DEFAULT_KIT_BRANCH
    commit = load_kit_commits(engine_root).get(name)
    return clone_kit(str(kit["repo"]), dest, branch=str(chosen), commit=commit)


def set_proxy_integrate(kit_root: Path) -> bool:
    """Set proxy.mode: integrate on a kit deploy.yaml. Returns True if changed."""
    deploy = kit_root / DEPLOY_NAME
    if not deploy.is_file():
        return False
    data = load_yaml(deploy)
    proxy = data.get("proxy")
    if not isinstance(proxy, dict):
        proxy = {"type": "caddy"}
        data["proxy"] = proxy
    proxy.setdefault("type", "caddy")
    if str(proxy.get("mode") or "").strip().lower() == "integrate":
        return False
    proxy["mode"] = "integrate"
    integrate = proxy.get("integrate")
    if not isinstance(integrate, dict):
        proxy["integrate"] = {"network": "easydeploy-net"}
    else:
        integrate.setdefault("network", "easydeploy-net")
    save_yaml(deploy, data)
    return True


def _merge_policy(target: dict, policy: Mapping[str, Any]) -> bool:
    changed = False
    for key, wanted in policy.items():
        if isinstance(wanted, Mapping):
            current = target.get(key)
            if not isinstance(current, dict):
                current = {}
                target[key] = current
                changed = True
            changed = _merge_policy(current, wanted) or changed
        elif target.get(key) != wanted:
            target[key] = wanted
            changed = True
    return changed


def apply_kit_policy(kit_root: Path, policy: Mapping[str, Any]) -> bool:
    """Enforce a deployment path's deploy.yaml values on a kit. Returns True if changed."""
    deploy = kit_root / DEPLOY_NAME
    if not policy or not deploy.is_file():
        return False
    data = load_yaml(deploy)
    if not _merge_policy(data, policy):
        return False
    save_yaml(deploy, data)
    return True


def disable_kit_backup_schedule(kit_root: Path) -> bool:
    """Turn off a kit's own backup timer. Returns True if changed."""
    deploy = kit_root / DEPLOY_NAME
    if not deploy.is_file():
        return False
    data = load_yaml(deploy)
    backup = data.get("backup")
    if not isinstance(backup, dict):
        return False
    schedule = backup.get("schedule")
    if not isinstance(schedule, dict) or schedule.get("enabled") is not True:
        return False
    schedule["enabled"] = False
    save_yaml(deploy, data)
    return True


def update_from_wizard(
    *,
    enabled: list[str],
    kits: list[dict[str, Any]],
    wire: bool,
    authorization_policy: str = "",
    path: Path = DEFAULT_ENGINE_PATH,
    example: Path | None = None,
    kit_branch: str | None = None,
    stack: str | None = None,
) -> None:
    config = load_or_init(path, example=example)
    engine = config.get("engine")
    if not isinstance(engine, dict):
        engine = {}
        config["engine"] = engine
    engine["network"] = "easydeploy-net"
    if kit_branch:
        engine["kit_branch"] = normalize_branch(kit_branch)
    if stack:
        engine["stack"] = get_stack(stack).name
    resolve_stack(config, enabled)

    identity = config.get("identity")
    if not isinstance(identity, dict):
        identity = {}
        config["identity"] = identity
    identity["wire"] = "auto" if wire else False
    identity.pop("authorization_policy", None)
    identity.pop("apply_kits", None)

    services = config.get("services")
    if not isinstance(services, dict):
        services = {}
        config["services"] = services

    by_name = {item["name"]: item for item in kits}
    enabled_set = set(enabled)
    catalog_names = {kit["name"] for kit in KIT_CATALOG}
    for kit in KIT_CATALOG:
        name = kit["name"]
        entry = services.get(name) if isinstance(services.get(name), dict) else {}
        discovered = by_name.get(name)
        if discovered:
            entry["path"] = discovered["rel_path"]
            entry["fragment"] = discovered["fragment"]
        else:
            entry.setdefault("path", f"../{kit['dirname']}")
            entry.setdefault("fragment", kit["fragment"])
        entry["enabled"] = name in enabled_set
        services[name] = entry

    for stale in [name for name in list(services) if name not in catalog_names]:
        services.pop(stale, None)

    save_yaml(path, config)


def main() -> None:
    parser = argparse.ArgumentParser(description="Edit engine.yaml")
    parser.add_argument("--print-discover", action="store_true")
    parser.add_argument("--discover", action="store_true")
    parser.add_argument("--clone", metavar="KIT", help="Clone or update a catalog kit next to the engine")
    parser.add_argument(
        "--branch",
        help=f"Git branch to clone (default: {DEFAULT_KIT_BRANCH})",
    )
    parser.add_argument(
        "--pin-kits",
        action="store_true",
        help=f"Write {KIT_LOCK_NAME} with the current tip of each kit branch",
    )
    parser.add_argument("--path", type=Path, default=DEFAULT_ENGINE_PATH)
    parser.add_argument("--engine-root", type=Path, default=PROJECT_ROOT)
    args = parser.parse_args()
    if args.pin_kits:
        try:
            for name, commit in pin_kits(args.engine_root, branch=args.branch).items():
                print(f"{name}: {commit}")
        except (RuntimeError, ValueError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            raise SystemExit(1) from exc
        return
    if args.print_discover:
        print(emit_wizard_discover(args.engine_root), end="")
        return
    if args.clone:
        try:
            print(clone_named_kit(args.clone, args.engine_root, branch=args.branch))
        except (
            KeyError,
            FileExistsError,
            RuntimeError,
            ValueError,
            subprocess.CalledProcessError,
        ) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            raise SystemExit(1) from exc
        return
    if args.discover:
        kits = discover_kits(args.engine_root)
        print(
            json.dumps(
                [
                    {
                        "name": item["name"],
                        "label": item["label"],
                        "rel_path": item["rel_path"],
                        "has_deploy": item["has_deploy"],
                        "has_wizard": item["has_wizard"],
                        "repo": item["repo"],
                    }
                    for item in kits
                ]
            )
        )


if __name__ == "__main__":
    main()

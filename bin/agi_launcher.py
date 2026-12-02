"""Antigravity (`agy`) cycle router launcher and dynamic model resolver.

Resolves the current workhorse (Neon High), advisor (Carbon highest effort),
and light (Hydrogen/Flash) model slugs dynamically from `agy models` using
`~/.gemini/config/agi.config.json`, caching the model catalog locally so
startup stays fast while adapting automatically when Google releases a new
top model under a new name.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = ROOT / "adapters" / "antigravity" / "agi.config.json"

EFFORT_LEVELS = ("max", "xhigh", "high", "medium", "low")
LIGHT_FAMILIES = frozenset({"hydrogen", "flash", "flash-lite", "lite", "nano"})
RESUME_FLAGS = frozenset({"-c", "--continue", "-r", "--resume", "--conversation"})
VALUE_FLAGS = frozenset({
    "--add-dir", "--agent", "--conversation", "--effort", "-i",
    "--input-format", "--json-schema", "--log-file", "--mode", "--model",
    "--output-format", "-p", "--print", "--print-timeout", "--project",
    "--prompt", "--prompt-interactive", "-r", "--resume", "--settings",
})
AGY_PASSTHROUGH_SUBCOMMANDS = frozenset({
    "acp", "agent", "agents", "changelog", "conversations", "install",
    "mcp", "mic-serve", "plugin", "plugins", "remote-control", "update", "usage",
})

DEFAULT_CONFIG: dict[str, Any] = {
    "cache_ttl_hours": 24,
    "mode": "auto",
    "workhorse": {
        "families": ["neon"],
        "effort_preference": ["high", "medium", "xhigh", "low"],
        "fallback_to_top_gemini": True,
        "fallback": "gemini-4-neon-high",
    },
    "advisor": {
        "families": ["carbon"],
        "effort_preference": ["max", "xhigh", "high", "medium"],
        "fallback_to_top_gemini": True,
        "fallback": "gemini-4-carbon-high",
    },
    "light": {
        "families": ["hydrogen", "flash"],
        "effort_preference": ["medium", "high", "low"],
        "fallback_to_top_gemini": False,
        "fallback": "gemini-4-hydrogen-medium",
    },
}


def config_dir() -> Path:
    return Path(os.environ.get("ANTIGRAVITY_CONFIG_DIR") or Path.home() / ".gemini" / "config")


def cli_home() -> Path:
    return Path(os.environ.get("ANTIGRAVITY_CLI_HOME") or Path.home() / ".gemini" / "antigravity-cli")


def load_config(path: Path | None = None) -> dict[str, Any]:
    candidates = [path] if path is not None else [config_dir() / "agi.config.json", DEFAULT_CONFIG_PATH]
    merged = json.loads(json.dumps(DEFAULT_CONFIG))
    for candidate in candidates:
        if candidate is None or not candidate.is_file():
            continue
        try:
            raw = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(raw, dict):
            continue
        for key, value in raw.items():
            if isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key].update(value)
            else:
                merged[key] = value
        break
    return merged


def parse_models_output(text: str) -> list[dict[str, str]]:
    """Parse `agy models` output into ordered [{'slug': ..., 'label': ...}] entries."""
    models: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.lower().startswith("fetching "):
            continue
        if "\t" in line:
            slug, label = line.split("\t", 1)
        else:
            parts = re.split(r"\s{2,}", line, maxsplit=1)
            if len(parts) == 2:
                slug, label = parts
            elif re.fullmatch(r"[a-z0-9][a-z0-9._-]+", line):
                slug, label = line, line
            else:
                continue
        slug = slug.strip()
        label = label.strip()
        if not slug or " " in slug or slug in seen:
            continue
        seen.add(slug)
        models.append({"slug": slug, "label": label or slug})
    return models


def is_standalone_gemini(slug: str) -> bool:
    low = slug.lower()
    return low.startswith("gemini-") and "orchestrator" not in low


def split_gemini_slug(slug: str) -> tuple[tuple[int, ...], str, str | None]:
    """Return (version_tuple, family, effort) for a Gemini model slug.

    Examples:
        gemini-4-neon-high        -> ((4,), "neon", "high")
        gemini-3-8-flash-medium   -> ((3, 8), "flash", "medium")
        gemini-5.1-carbon-xhigh   -> ((5, 1), "carbon", "xhigh")
    """
    low = slug.lower()
    tokens = [t for t in low.split("-") if t]
    if not tokens or tokens[0] != "gemini":
        return (), low, None
    tokens = tokens[1:]
    effort: str | None = None
    if tokens and tokens[-1] in EFFORT_LEVELS:
        effort = tokens.pop()
    version: list[int] = []
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if re.fullmatch(r"\d+(?:\.\d+)*", tok):
            version.extend(int(part) for part in tok.split("."))
            idx += 1
        else:
            break
    family = "-".join(tokens[idx:]) if idx < len(tokens) else ""
    return tuple(version), family, effort


def cache_file() -> Path:
    return cli_home() / "agi-models-cache.json"


def read_cached_models(ttl_hours: float, path: Path | None = None) -> tuple[list[dict[str, str]] | None, bool]:
    """Return (models, is_fresh). Returns (None, False) if missing or unreadable."""
    target = path or cache_file()
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
        models = payload.get("models")
        fetched_at = float(payload.get("fetched_at", 0))
    except (OSError, ValueError, TypeError, AttributeError):
        return None, False
    if not isinstance(models, list) or not models:
        return None, False
    age = max(0.0, time.time() - fetched_at)
    return models, age < max(0.0, ttl_hours) * 3600.0


def write_cached_models(models: list[dict[str, str]], path: Path | None = None) -> None:
    if not models:
        return
    target = path or cache_file()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps({"fetched_at": time.time(), "models": models}, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError:
        pass


def fetch_models_live(agy_bin: str, timeout: int = 25) -> list[dict[str, str]]:
    try:
        proc = subprocess.run(
            [agy_bin, "models"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    return parse_models_output(proc.stdout)


def get_model_catalog(
    agy_bin: str,
    config: dict[str, Any],
    *,
    refresh: bool = False,
    cache_path: Path | None = None,
) -> tuple[list[dict[str, str]], str]:
    """Return (models, source) where source is 'cache', 'live', 'stale-cache', or 'none'."""
    ttl = float(config.get("cache_ttl_hours", 24))
    cached, fresh = read_cached_models(ttl, cache_path)
    if cached and fresh and not refresh:
        return cached, "cache"
    live = fetch_models_live(agy_bin)
    if live:
        write_cached_models(live, cache_path)
        return live, "live"
    if cached:
        return cached, "stale-cache"
    return [], "none"


def _pick_effort(entries: list[tuple[int, dict[str, str], str | None]], efforts: list[str]) -> dict[str, str]:
    for want in efforts:
        for _, item, eff in entries:
            if eff == want:
                return item
    return entries[0][1]


def _select_from_family(
    indexed_gemini: list[tuple[int, dict[str, str], tuple[int, ...], str, str | None]],
    family: str,
    efforts: list[str],
) -> dict[str, str] | None:
    target = family.lower()
    matches = [row for row in indexed_gemini if row[3] == target or target in row[3].split("-")]
    if not matches:
        return None
    best_version = max(row[2] for row in matches)
    top_group = [(row[0], row[1], row[4]) for row in matches if row[2] == best_version]
    top_group.sort(key=lambda r: r[0])
    return _pick_effort(top_group, efforts)


def resolve_role(
    role: str,
    catalog: list[dict[str, str]],
    config: dict[str, Any],
    *,
    effort_override: str | None = None,
    exclude_families: set[str] | None = None,
) -> dict[str, str | None]:
    """Resolve a role ('workhorse', 'advisor', 'light') to a concrete model slug."""
    role_cfg = config.get(role) if isinstance(config.get(role), dict) else {}
    env_map = {"workhorse": "AGI_MODEL", "advisor": "AGI_ADVISOR_MODEL", "light": "AGI_LIGHT_MODEL"}
    explicit = os.environ.get(env_map.get(role, ""), "").strip() or str(role_cfg.get("model") or "").strip()

    efforts = [str(e).lower() for e in role_cfg.get("effort_preference") or ["high", "medium", "xhigh", "low"]]
    if effort_override:
        eff = effort_override.lower()
        efforts = [eff] + [e for e in efforts if e != eff]

    if explicit:
        for item in catalog:
            if item["slug"].lower() == explicit.lower() or item["label"].lower() == explicit.lower():
                if effort_override and is_standalone_gemini(item["slug"]):
                    ver, fam, _ = split_gemini_slug(item["slug"])
                    for alt in catalog:
                        if is_standalone_gemini(alt["slug"]):
                            aver, afam, aeff = split_gemini_slug(alt["slug"])
                            if aver == ver and afam == fam and aeff == effort_override.lower():
                                return {"slug": alt["slug"], "label": alt["label"], "source": "explicit", "note": None}
                return {"slug": item["slug"], "label": item["label"], "source": "explicit", "note": None}
        return {"slug": explicit, "label": explicit, "source": "explicit", "note": None}

    indexed_gemini = []
    for idx, item in enumerate(catalog):
        if is_standalone_gemini(item["slug"]):
            ver, fam, eff = split_gemini_slug(item["slug"])
            indexed_gemini.append((idx, item, ver, fam, eff))

    families = [str(f).lower() for f in role_cfg.get("families") or []]
    for fam in families:
        picked = _select_from_family(indexed_gemini, fam, efforts)
        if picked is not None:
            return {"slug": picked["slug"], "label": picked["label"], "source": "matched", "note": None}

    if indexed_gemini and role_cfg.get("fallback_to_top_gemini", True):
        # Prefer non-light Gemini models first; for advisor, prefer a distinct flagship family if present.
        candidates = [row for row in indexed_gemini if row[3] not in LIGHT_FAMILIES] or indexed_gemini
        if exclude_families:
            distinct = [row for row in candidates if row[3] not in exclude_families]
            if distinct:
                candidates = distinct
        # Antigravity lists the newest flagship first; still prefer higher major version if present.
        best_version = max(row[2] for row in candidates)
        version_group = [row for row in candidates if row[2] == best_version]
        top_family = version_group[0][3]
        family_entries = [(row[0], row[1], row[4]) for row in version_group if row[3] == top_family]
        picked = _pick_effort(family_entries, efforts)
        wanted = ", ".join(families) if families else role
        note = (
            f"agi: preferred {role} family ({wanted}) not in `agy models`; "
            f"using top available Gemini model '{picked['slug']}'"
        )
        return {"slug": picked["slug"], "label": picked["label"], "source": "auto-top", "note": note}

    fallback = str(role_cfg.get("fallback") or DEFAULT_CONFIG[role]["fallback"])
    note = None if catalog else f"agi: could not query `agy models`; using configured fallback '{fallback}'"
    return {"slug": fallback, "label": fallback, "source": "fallback", "note": note}


def find_agy(override: str | None = None) -> str:
    if override:
        return override
    for candidate in ("agy", "agy.exe"):
        found = shutil.which(candidate)
        if found:
            return found
    if os.name == "nt":
        local = Path(os.environ.get("LOCALAPPDATA", ""))
        for rel in (
            Path("Programs") / "Antigravity" / "bin" / "agy.exe",
            Path("Google") / "Antigravity" / "bin" / "agy.exe",
        ):
            path = local / rel
            if path.is_file():
                return str(path)
    return "agy"


def _scan_flags(args: list[str]) -> dict[str, Any]:
    """Inspect user CLI args for existing --model/--effort/--agent/--mode/resume flags."""
    found: dict[str, Any] = {
        "has_model": False,
        "has_effort": False,
        "effort_value": None,
        "has_agent": False,
        "agent_value": None,
        "has_mode": False,
        "is_resume": False,
        "is_print": False,
        "first_positional_index": None,
    }
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            break
        key, has_eq, eq_val = arg.partition("=")
        if key in RESUME_FLAGS:
            found["is_resume"] = True
        if key in ("-p", "--print", "--prompt"):
            found["is_print"] = True
        if key == "--model":
            found["has_model"] = True
        elif key == "--effort":
            found["has_effort"] = True
            found["effort_value"] = eq_val if has_eq else (args[i + 1] if i + 1 < len(args) else None)
        elif key == "--agent":
            found["has_agent"] = True
            found["agent_value"] = eq_val if has_eq else (args[i + 1] if i + 1 < len(args) else None)
        elif key == "--mode":
            found["has_mode"] = True
        elif not arg.startswith("-") and found["first_positional_index"] is None:
            found["first_positional_index"] = i
        if not has_eq and key in VALUE_FLAGS:
            i += 2
            continue
        i += 1
    return found


def build_router_command(
    agy_bin: str,
    user_args: list[str],
    catalog: list[dict[str, str]],
    config: dict[str, Any],
) -> tuple[list[str], dict[str, str], list[str]]:
    """Build the argv, extra env vars, and stderr notes for an `agi` launch."""
    notes: list[str] = []
    args = list(user_args)

    # Convenience alias: `agi resume [id]` -> `agy --continue` / `agy --resume <id>`
    if args and args[0] == "resume":
        rest = args[1:]
        if rest and not rest[0].startswith("-"):
            args = ["--resume", rest[0], *rest[1:]]
        else:
            args = ["--continue", *rest]

    # Direct agy maintenance subcommands pass straight through without router flags.
    if args and args[0] in AGY_PASSTHROUGH_SUBCOMMANDS:
        return [agy_bin, *args], {}, notes

    info = _scan_flags(args)
    agent_name = (info["agent_value"] or "").strip().lower()
    non_router_agent = bool(info["has_agent"] and agent_name and agent_name != "agi-router")
    env = {} if non_router_agent else {"AGENT_ROLE": "router"}
    cmd = [agy_bin]

    # Do not inject --agent on resume: switching agents in Antigravity forks the conversation.
    if not info["is_resume"] and not info["has_agent"]:
        cmd.extend(["--agent", "agi-router"])

    if not info["has_mode"]:
        mode = str(config.get("mode") or "").strip()
        if mode:
            cmd.extend(["--mode", mode])

    if not info["has_model"]:
        effort_override = info["effort_value"] or os.environ.get("AGI_EFFORT", "").strip() or None
        explicit_env_model = bool(os.environ.get("AGI_MODEL", "").strip())
        # On resume, preserve the conversation's saved model unless the user asked to override it.
        if not info["is_resume"] or effort_override or explicit_env_model:
            if non_router_agent and "carbon" in agent_name:
                workhorse = resolve_role("workhorse", catalog, config)
                _, wf, _ = split_gemini_slug(workhorse["slug"] or "")
                resolved = resolve_role(
                    "advisor",
                    catalog,
                    config,
                    effort_override=effort_override,
                    exclude_families={wf} if wf else set(),
                )
            elif non_router_agent and agent_name == "worker-light":
                resolved = resolve_role("light", catalog, config, effort_override=effort_override)
            else:
                if non_router_agent and agent_name.startswith("advanced-research-") and not effort_override:
                    effort_override = "xhigh"
                resolved = resolve_role("workhorse", catalog, config, effort_override=effort_override)
            slug = resolved["slug"]
            if resolved["note"]:
                notes.append(resolved["note"])
            if slug:
                cmd.extend(["--model", slug])
                # If user didn't pass --effort and the resolved slug already encodes effort, avoid redundant --effort.
                _, _, slug_effort = split_gemini_slug(slug)
                if effort_override and not info["has_effort"] and slug_effort != effort_override.lower():
                    cmd.extend(["--effort", effort_override])

    # Bare positional prompt (`agi "Route next package"` or `agi -c "Continue"`) becomes `-i "..."`.
    pos_idx = info["first_positional_index"]
    if pos_idx is not None and not info["is_print"]:
        prompt_text = args.pop(pos_idx)
        args.extend(["-i", prompt_text])

    cmd.extend(args)
    return cmd, env, notes


def build_advise_command(
    agy_bin: str,
    advise_args: list[str],
    catalog: list[dict[str, str]],
    config: dict[str, Any],
    *,
    stdin_text: str | None = None,
    stdin_reader: Any = None,
) -> tuple[list[str], list[str]]:
    """Build the headless `agy -p` command for consulting the Carbon Advisor."""
    notes: list[str] = []
    as_json = False
    extra_flags: list[str] = []
    prompt_parts: list[str] = []
    i = 0
    while i < len(advise_args):
        arg = advise_args[i]
        if arg == "--":
            extra_flags.extend(advise_args[i + 1:])
            break
        if arg == "--json":
            as_json = True
            i += 1
            continue
        if arg.startswith("-"):
            key, has_eq, _ = arg.partition("=")
            extra_flags.append(arg)
            if not has_eq and key in VALUE_FLAGS and i + 1 < len(advise_args):
                extra_flags.append(advise_args[i + 1])
                i += 2
                continue
            i += 1
            continue
        prompt_parts.append(arg)
        i += 1

    prompt = " ".join(prompt_parts).strip()
    if not prompt:
        if stdin_text is None and stdin_reader is not None:
            stdin_text = stdin_reader()
        if stdin_text:
            prompt = stdin_text.strip()
    if not prompt:
        raise ValueError("agi advise requires a prompt argument or text on stdin.")

    workhorse = resolve_role("workhorse", catalog, config)
    _, workhorse_fam, _ = split_gemini_slug(workhorse["slug"] or "")
    exclude = {workhorse_fam} if workhorse_fam else set()

    info = _scan_flags(extra_flags)
    cmd = [agy_bin, "-p", prompt]
    if not info["has_agent"]:
        cmd.extend(["--agent", "advisor"])
    if not info["has_model"]:
        effort_override = info["effort_value"] or os.environ.get("AGI_ADVISOR_EFFORT", "").strip() or None
        resolved = resolve_role("advisor", catalog, config, effort_override=effort_override, exclude_families=exclude)
        if resolved["note"]:
            notes.append(resolved["note"])
        if resolved["slug"]:
            cmd.extend(["--model", resolved["slug"]])
    if "--output-format" not in " ".join(extra_flags):
        cmd.extend(["--output-format", "json" if as_json else "text"])
    cmd.extend(extra_flags)
    return cmd, notes


def print_help() -> None:
    print(
        "agi - Antigravity (agy) cycle router launcher\n\n"
        "Usage:\n"
        "  agi [agy flags...]                  Start an interactive agi-router session on the workhorse model\n"
        "  agi \"<prompt>\"                      Start an interactive router session with an initial prompt\n"
        "  agi resume [conversation-id]        Continue the latest or named router conversation\n"
        "  agi advise \"<brief>\" [--json]       Consult the Carbon Advisor in a fresh headless session\n"
        "  agi models [--refresh] [--json]     Show dynamically resolved workhorse/advisor/light models\n"
        "  agi --dry-run [...]                 Print the resolved agy command without running it\n"
        "  agi --refresh-models [...]          Refresh the cached `agy models` catalog before running\n\n"
        "Configuration: ~/.gemini/config/agi.config.json\n"
        "Environment overrides: AGI_MODEL, AGI_EFFORT, AGI_ADVISOR_MODEL, AGI_LIGHT_MODEL"
    )


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    agy_override: str | None = None
    config_override: Path | None = None
    dry_run = False
    refresh = False

    cleaned: list[str] = []
    i = 0
    while i < len(raw):
        arg = raw[i]
        if arg == "--agy" and i + 1 < len(raw):
            agy_override = raw[i + 1]
            i += 2
            continue
        if arg == "--config" and i + 1 < len(raw):
            config_override = Path(raw[i + 1])
            i += 2
            continue
        if arg == "--dry-run":
            dry_run = True
            i += 1
            continue
        if arg == "--refresh-models":
            refresh = True
            i += 1
            continue
        cleaned.append(arg)
        i += 1

    if cleaned in (["-h"], ["--help"], ["help"]):
        print_help()
        return 0

    agy_bin = find_agy(agy_override)
    config = load_config(config_override)

    if cleaned and cleaned[0] == "models":
        sub = cleaned[1:]
        refresh = refresh or ("--refresh" in sub)
        as_json = "--json" in sub
        catalog, source = get_model_catalog(agy_bin, config, refresh=refresh)
        workhorse = resolve_role("workhorse", catalog, config)
        workhorse_xhigh = resolve_role("workhorse", catalog, config, effort_override="xhigh")
        _, wf, _ = split_gemini_slug(workhorse["slug"] or "")
        advisor = resolve_role("advisor", catalog, config, exclude_families={wf} if wf else set())
        light = resolve_role("light", catalog, config)
        report = {
            "catalog_source": source,
            "catalog_count": len(catalog),
            "workhorse": workhorse,
            "workhorse_xhigh": workhorse_xhigh,
            "advisor": advisor,
            "light": light,
        }
        if as_json:
            print(json.dumps(report, indent=2))
        else:
            print(f"Catalog: {source} ({len(catalog)} models)")
            for name in ("workhorse", "workhorse_xhigh", "advisor", "light"):
                entry = report[name]
                print(f"  {name:16s} {entry['slug']}  ({entry['source']})")
                if entry.get("note"):
                    print(f"    note: {entry['note']}")
        return 0

    if cleaned and cleaned[0] == "advise":
        sub = cleaned[1:]
        if "--refresh" in sub:
            refresh = True
            sub = [a for a in sub if a != "--refresh"]
        catalog, _ = get_model_catalog(agy_bin, config, refresh=refresh)
        stdin_reader = (lambda: sys.stdin.read()) if not sys.stdin.isatty() else None
        try:
            cmd, notes = build_advise_command(agy_bin, sub, catalog, config, stdin_reader=stdin_reader)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        for note in notes:
            print(note, file=sys.stderr)
        if dry_run:
            print(json.dumps({"command": cmd, "env": {}}, indent=2))
            return 0
        return subprocess.run(cmd, check=False).returncode

    catalog, _ = get_model_catalog(agy_bin, config, refresh=refresh)
    cmd, extra_env, notes = build_router_command(agy_bin, cleaned, catalog, config)
    for note in notes:
        print(note, file=sys.stderr)
    if dry_run:
        print(json.dumps({"command": cmd, "env": extra_env}, indent=2))
        return 0
    env = dict(os.environ)
    env.update(extra_env)
    return subprocess.run(cmd, env=env, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())

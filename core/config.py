"""Loads configuration from YAML into simple dataclasses."""
from __future__ import annotations

import os
import re
import sys
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


def get_base_dir() -> Path:
    """Directory base dell'applicazione.
    Se congelata con PyInstaller, punta alla cartella dell'eseguibile,
    altrimenti alla cartella radice del codice sorgente.
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_bundle_dir() -> Path:
    """Directory dei file di risorsa distribuiti (bundled assets).
    In PyInstaller punta a sys._MEIPASS, altrimenti a BASE_DIR.
    """
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return get_base_dir()


BASE_DIR = get_base_dir()
BUNDLE_DIR = get_bundle_dir()
ENV_FILE = BASE_DIR / ".env"


def _load_dotenv(path: Path = ENV_FILE) -> None:
    """Loads a .env file (simple parser: VAR=value, comments, no export)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        # Do not overwrite variables already present in the environment
        if k and k not in os.environ:
            os.environ[k] = v


def reload_dotenv(path: Path = ENV_FILE) -> None:
    """Ricarica le variabili d'ambiente da un file .env forzando l'aggiornamento."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k:
            os.environ[k] = v


_load_dotenv()


def _load(path: Path) -> dict:
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
        return data if isinstance(data, dict) else {}


@dataclass
class Config:
    settings: dict = field(default_factory=dict)
    monitors: list = field(default_factory=list)
    users: list = field(default_factory=list)

    @property
    def active_monitors(self) -> list:
        return [m for m in self.monitors if m.get("enabled", True)]

    @classmethod
    def load(cls, config_dir: Path | None = None) -> "Config":
        cfg_dir = config_dir or (BASE_DIR / "config")
        bundle_cfg = BUNDLE_DIR / "config"

        # Se la cartella config/ non esiste localmente ma è presente nel bundle (es. pyinstaller),
        # prova a copiarla per rendere modificabili settings.yaml e monitors.yaml
        if config_dir is None and not cfg_dir.exists() and bundle_cfg.exists() and bundle_cfg != cfg_dir:
            try:
                import shutil
                shutil.copytree(bundle_cfg, cfg_dir)
            except Exception:
                pass

        settings_path = cfg_dir / "settings.yaml"
        if not settings_path.exists() and (bundle_cfg / "settings.yaml").exists():
            settings_path = bundle_cfg / "settings.yaml"

        monitors_path = cfg_dir / "monitors.yaml"
        if not monitors_path.exists() and (bundle_cfg / "monitors.yaml").exists():
            monitors_path = bundle_cfg / "monitors.yaml"

        settings = _load(settings_path)
        monitors = _load(monitors_path).get("monitors", [])
        users_path = cfg_dir / "users.yaml"
        users = _load(users_path).get("users", [])
        return cls(settings=settings, monitors=monitors, users=users)


def configs_for_users(cfg: Config) -> list[tuple[str, Config, str]]:
    """Build isolated per-user configurations from ``config/users.yaml``.

    Each profile must have a unique ID and Telegram destination chat. Profiles may
    share one bot token; their commands are routed by chat to the right controller.
    """
    profiles = cfg.users
    if not profiles:
        return []
    if not isinstance(profiles, list):
        raise ValueError("La sezione 'users' in config/users.yaml deve essere una lista.")

    configs = []
    seen_ids = set()
    seen_env_ids = set()
    seen_chat_ids = set()
    shared_settings = deepcopy(cfg.settings)
    for key in ("auth", "telegram", "commute", "users"):
        shared_settings.pop(key, None)

    for profile in profiles:
        if not isinstance(profile, dict):
            raise ValueError("Ogni profilo in config/users.yaml deve essere una mappa YAML.")
        user_id = str(profile.get("id", "")).strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]+", user_id):
            raise ValueError(f"ID profilo non valido: {user_id!r}; usare lettere, numeri, '-' o '_'.")
        normalized_id = user_id.casefold()
        if normalized_id in {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}:
            raise ValueError(f"ID profilo riservato dal filesystem Windows: {user_id}")
        if normalized_id in seen_ids:
            raise ValueError(f"ID profilo duplicato in config/users.yaml: {user_id}")
        seen_ids.add(normalized_id)
        env_id = user_id.upper().replace("-", "_")
        if env_id in seen_env_ids:
            raise ValueError(f"ID profilo ambiguo per le variabili ambiente: {user_id}")
        seen_env_ids.add(env_id)

        profile_settings = deepcopy(shared_settings)
        for section_name in ("auth", "telegram", "session", "browser", "commute"):
            section_cfg = profile.get(section_name)
            if section_cfg is not None:
                if not isinstance(section_cfg, dict):
                    raise ValueError(f"La sezione '{section_name}' del profilo {user_id} deve essere una mappa.")
                inherited = profile_settings.get(section_name, {})
                profile_settings[section_name] = {**inherited, **section_cfg}

        auth = profile_settings.get("auth")
        if not isinstance(auth, dict) or not auth:
            raise ValueError(f"Il profilo {user_id} deve definire la propria sezione 'auth'.")
        telegram_cfg = profile_settings.get("telegram")
        if not isinstance(telegram_cfg, dict):
            raise ValueError(f"Il profilo {user_id} deve definire la propria sezione 'telegram'.")

        env_prefix = f"USER_{env_id}_"
        token = str(os.environ.get(env_prefix + "TG_TOKEN") or telegram_cfg.get("token", "")).strip()
        chat_id = str(os.environ.get(env_prefix + "TG_CHAT_ID") or telegram_cfg.get("chat_id", "")).strip()
        secondary_chat_id = (
            os.environ.get(env_prefix + "TG_CHAT_ID_SECONDARY")
            or telegram_cfg.get("chat_id_secondary", "")
        )
        secondary_chat_id = str(secondary_chat_id).strip()
        if not token or not chat_id:
            raise ValueError(
                f"Il profilo {user_id} deve configurare telegram.token e telegram.chat_id "
                f"(oppure USER_{user_id.upper()}_TG_TOKEN e USER_{user_id.upper()}_TG_CHAT_ID)."
            )
        profile_chat_ids = {str(chat_id)}
        if secondary_chat_id:
            profile_chat_ids.add(str(secondary_chat_id))
        if seen_chat_ids.intersection(profile_chat_ids):
            raise ValueError(
                f"Una chat Telegram è assegnata a più profili (profilo {user_id}); "
                "le destinazioni devono essere separate per non condividere notifiche sanitarie."
            )
        seen_chat_ids.update(profile_chat_ids)

        telegram_cfg = deepcopy(telegram_cfg)
        telegram_cfg.update({
            "token": token,
            "chat_id": str(chat_id),
            "chat_id_secondary": str(secondary_chat_id or ""),
        })
        profile_settings["telegram"] = telegram_cfg
        profile_settings["_env_prefix"] = env_prefix

        user_monitors = profile.get("monitors", [])
        if not isinstance(user_monitors, list):
            raise ValueError(f"La sezione 'monitors' del profilo {user_id} deve essere una lista.")
        if any(not isinstance(monitor, dict) or not monitor.get("id") for monitor in user_monitors):
            raise ValueError(f"Ogni monitor del profilo {user_id} deve essere una mappa con un 'id'.")
        monitor_ids = [str(monitor["id"]) for monitor in user_monitors]
        if len(monitor_ids) != len(set(monitor_ids)):
            raise ValueError(f"Il profilo {user_id} contiene ID monitor duplicati.")

        data_dir = str(Path("data") / "users" / user_id)
        session_cfg = deepcopy(profile_settings.get("session", {}))
        session_cfg["cookie_files"] = str(Path(data_dir) / "cookies")
        profile_settings["session"] = session_cfg
        profile_settings["debug"] = {
            **profile_settings.get("debug", {}),
            "dump_dir": str(Path(data_dir) / "debug"),
        }
        configs.append((user_id, Config(settings=profile_settings, monitors=user_monitors), data_dir))

    return configs


def section(cfg: Config, name: str) -> dict:
    return cfg.settings.get(name, {})


def env_token(var: str, cfg_value: str) -> str:
    """Considers environment variable (for Docker) with fallback to YAML config."""
    return os.environ.get(var, "") or cfg_value or ""

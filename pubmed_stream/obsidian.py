"""Open a knowledge graph in Obsidian.

Obsidian opens a note from another program through its URI scheme,
``obsidian://open?path=...`` (https://obsidian.md/help/uri), but only in a
folder it already knows as a vault. A new graph can be added in Obsidian
with **Open folder as vault**, or with ``register=True`` while Obsidian is
closed. Registration edits Obsidian's private registry, keeping a backup.
"""

import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import List, Optional, Tuple, Union
from urllib.parse import quote

PathLike = Union[str, Path]


def config_path() -> Path:
    """Where Obsidian lists the vaults it knows, on this operating system."""
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "obsidian" / "obsidian.json"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "obsidian" / "obsidian.json"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "obsidian" / "obsidian.json"


def known_vaults(config: Optional[PathLike] = None) -> List[Path]:
    """The vault folders Obsidian knows; empty when Obsidian is not installed."""
    try:
        data = json.loads(Path(config or config_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    vaults = data.get("vaults", {}) if isinstance(data, dict) else {}
    if not isinstance(vaults, dict):
        return []
    return [Path(v["path"]) for v in vaults.values()
            if isinstance(v, dict) and isinstance(v.get("path"), str) and v["path"]]


def _same(a: Path, b: Path) -> bool:
    a, b = os.path.normcase(str(a.resolve())), os.path.normcase(str(b.resolve()))
    return a == b


def open_uri(path: Path, note: str = "PubMed Stream.md") -> str:
    """The Obsidian URI that opens *note* in the vault at *path*."""
    return "obsidian://open?path=" + quote(str((path / note).resolve()), safe="")


def _require_obsidian_closed() -> None:
    """Refuse registry writes if Obsidian is running or cannot be checked."""
    if sys.platform == "win32":
        command = ["tasklist", "/FI", "IMAGENAME eq Obsidian.exe", "/FO", "CSV", "/NH"]
    else:
        command = ["pgrep", "-i", "-x", "obsidian"]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ValueError("Could not check whether Obsidian is closed; use Open folder as vault instead.") from e
    if sys.platform == "win32":
        running = "obsidian.exe" in result.stdout.lower()
        valid = result.returncode == 0
    else:
        running = result.returncode == 0
        valid = result.returncode in (0, 1)
    if not valid:
        raise ValueError("Could not check whether Obsidian is closed; use Open folder as vault instead.")
    if running:
        raise ValueError("Quit Obsidian completely, then rerun this command with --register. "
                         "Obsidian could overwrite the registration while it is running.")


def register_vault(kg_dir: PathLike, config: Optional[PathLike] = None) -> Optional[Path]:
    """Register an existing graph, returning its registry backup (None if known).

    This is an opt-in workaround: Obsidian has no documented registration
    API. Never repair an unfamiliar registry or write while Obsidian runs.
    """
    path = Path(kg_dir).expanduser().resolve()
    if not path.is_dir():
        raise ValueError(f"{path} does not exist")
    if any(_same(path, vault) for vault in known_vaults(config)):
        return None
    if not (path / "PubMed Stream.md").is_file():
        raise ValueError(f"{path} has no PubMed Stream.md; choose a knowledge graph folder.")
    _require_obsidian_closed()
    registry = Path(config or config_path()).expanduser()
    try:
        original = registry.read_bytes()
    except FileNotFoundError as e:
        raise ValueError("Obsidian's vault registry was not found. Start Obsidian once, quit it, "
                         "then rerun with --register, or use Open folder as vault.") from e
    try:
        data = json.loads(original)
    except (ValueError, UnicodeError) as e:
        raise ValueError("Obsidian's vault registry is invalid; it was left unchanged.") from e
    if (not isinstance(data, dict) or not isinstance(data.get("vaults"), dict)
            or any(not isinstance(v, dict) or not isinstance(v.get("path"), str) or not v["path"]
                   for v in data["vaults"].values())):
        raise ValueError("Obsidian's vault registry has an unfamiliar format; it was left unchanged.")
    vault_id = secrets.token_hex(8)
    while vault_id in data["vaults"]:
        vault_id = secrets.token_hex(8)
    data["vaults"][vault_id] = {"path": str(path), "ts": int(time.time() * 1000)}
    backup = registry.with_name(registry.name + ".pubmed-stream-" + secrets.token_hex(8) + ".bak")
    with backup.open("xb") as stream:
        stream.write(original)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=registry.parent,
                                         prefix=".pubmed-stream-", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, registry.stat().st_mode & 0o777)
        _require_obsidian_closed()
        if registry.read_bytes() != original:
            raise ValueError("Obsidian's vault registry changed during registration; rerun the command.")
        os.replace(temporary, registry)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return backup


def open_vault(kg_dir: PathLike, config: Optional[PathLike] = None, launch: bool = True,
               register: bool = False) -> Tuple[bool, str]:
    """Open a knowledge graph's home note in Obsidian.

    Returns ``(opened, message)``.  When Obsidian does not know the folder
    yet, ``register=True`` adds it while Obsidian is closed. ``launch=False``
    never changes the registry or launches the app.
    """
    path = Path(kg_dir).expanduser().resolve()
    if not path.is_dir():
        return False, f"{path} does not exist"
    backup = None
    if not any(_same(path, vault) for vault in known_vaults(config)) and register and launch:
        try:
            backup = register_vault(path, config)
        except (OSError, ValueError) as e:
            return False, f"Could not register {path.name}: {e}"
    if not any(_same(path, vault) for vault in known_vaults(config)):
        return False, (f"Obsidian does not know this knowledge graph yet. Open it once in Obsidian: choose "
                       f"Open folder as vault, and select\n  {path}\n"
                       "Or quit Obsidian and rerun this command with --register to add it automatically.\n"
                       "After that, 'pubmed-stream open' opens it directly.")
    uri = open_uri(path)
    registered = f"Registered {path.name}. Registry backup: {backup}\n" if backup else ""
    if launch:
        try:
            if sys.platform == "win32":
                os.startfile(uri)   # noqa: S606 - hands the URI to Obsidian
            else:
                subprocess.run(["open" if sys.platform == "darwin" else "xdg-open", uri], check=True)
        except (OSError, subprocess.CalledProcessError) as e:
            return False, registered + f"Could not start Obsidian: {e}\nOpen this link instead: {uri}"
    return True, registered + f"Opened {path.name} in Obsidian"

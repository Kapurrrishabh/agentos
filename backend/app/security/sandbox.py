"""Run a program that agents wrote where it can do no harm: macOS itself holds it back.

Everything is forbidden that is not named here. A program reads macOS, its own Python and the
folders it is given. It writes only in those folders, reaches no network and no other app, and
cannot make links to files elsewhere. This is the sandbox that macOS uses for its own services. It
is a second wall. The first one stays: nothing runs without a yes of the person.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import tempfile
from contextlib import suppress
from pathlib import Path, PurePosixPath

from app.security.env_policy import EnvProfile, SubprocessEnvSanitizer

SANDBOX = "/usr/bin/sandbox-exec"
_PROBE = (
    "import importlib,json,sys\n"
    "ok=[]\n"
    "for name in sys.argv[1:]:\n"
    "    try:\n"
    "        importlib.import_module(name)\n"
    "        ok.append(name)\n"
    "    except BaseException:\n"
    "        pass\n"
    "print('\\n'+json.dumps(ok))\n"
)
PROBE_SECONDS = 25


def has_sandbox() -> bool:
    return os.access(SANDBOX, os.X_OK)


def sandboxed(argv: list[str], writable: list[Path], *, scratch: bool = False) -> list[str]:
    """``argv`` inside the sandbox. Without a sandbox on this system it stays as it is.

    ``scratch`` is for programs of macOS that insist on the temporary folder of the person: they
    may use hidden files there and those whose name is nothing but a random number, no others.
    """
    if not has_sandbox():
        return argv
    own = " ".join(f"(subpath {_quoted(place)})" for place in writable)
    # The file that says where the history of a copy is. Changed, it would mislead Git later.
    links = " ".join(f"(subpath {_quoted(place / '.git')})" for place in writable)
    system = " ".join(f'(subpath "{place}")' for place in _SYSTEM)
    program = " ".join(_of_program(Path(argv[0])))
    profile = (
        '(version 1)(deny default)(import "system.sb")'
        # What system.sb brings along and a program that makes a file does not need: services that
        # work outside of this sandbox, or that load something from the network for it.
        '(deny mach-lookup (xpc-service-name-prefix "") (global-name "com.apple.trustd")'
        ' (global-name "com.apple.trustd.agent"))'
        "(allow process-fork)(allow signal (target same-sandbox))(allow sysctl-read)"
        # The arguments and the environment of other programs can hold keys.
        # Only both rules together stop that, neither one alone.
        '(deny sysctl-read (sysctl-name-prefix "kern.procargs"))'
        "(deny process-info*)(allow process-info* (target self))"
        "(allow ipc-posix-sem)(allow ipc-posix-shm)(allow file-read-metadata)"
        f"(allow process-exec* file-read* file-map-executable {system})"
        # Another name for the whole disk, and what services of the person keep.
        '(deny file-read* (subpath "/System/Volumes/Data") (subpath "/opt/homebrew/var")'
        ' (subpath "/usr/local/var"))'
        f"(allow process-exec* file-read* file-map-executable {program} {own})"
        '(allow file-read* (literal "/") (literal "/dev/null") (literal "/dev/zero")'
        ' (literal "/Library/Preferences/com.apple.dt.Xcode.plist")'  # For the python3 of macOS.
        ' (literal "/dev/random") (literal "/dev/urandom") (subpath "/dev/fd"))'
        f'(deny file-write*)(allow file-write* {own} (literal "/dev/null"))'
        # What system.sb allows of these is not needed. Asking another program would be a way out.
        "(deny network*)(deny file-link)(deny appleevent-send)(deny lsopen)(deny job-creation)"
        '(deny process-exec (literal "/usr/bin/osascript") (literal "/usr/bin/open")'
        ' (literal "/bin/launchctl") (literal "/usr/bin/security"))'
        f"{_scratch() if scratch else ''}"
        f"(deny file-write* {links})"
        # A child in a session of its own would go on after the program has ended. There are other
        # ways to get one, so a program also has nothing in reach that is still used then.
        "(deny syscall-unix (syscall-number SYS_setsid) (syscall-number SYS_setpgid))"
    )
    return [SANDBOX, "-p", profile, *argv]


def _scratch() -> str:
    place = re.escape(os.path.realpath(os.confstr(65537) or "/nowhere"))
    names = " ".join(
        f'(require-all (regex #"^{place}/{name}$") (vnode-type REGULAR-FILE))'
        for name in ("[0-9A-F-]+", "[.][^/]*")
    )
    return f"(allow file-read* file-write* {names})"


_SYSTEM = (
    "/System",
    "/usr",
    "/bin",
    "/sbin",
    "/opt",
    "/Library/Frameworks",
    "/Library/Developer",
    "/Library/Fonts",
    "/Library/Apple",
    "/Library/ColorSync",
    "/Applications/Xcode.app/Contents",  # The python3 of macOS lies there.
    "/private/etc",
    "/private/var/db/dyld",
    "/private/var/db/timezone",
    "/private/var/select",
)


def _of_program(program: Path) -> list[str]:
    """What the program itself needs to start: its file, and the folder of its Python."""
    needed = [f"(literal {_quoted(program)})"]
    if (program.parent.parent / "pyvenv.cfg").is_file():
        needed.append(f"(subpath {_quoted(program.parent.parent)})")
    whole = program.resolve().parent.parent
    home = Path.home().resolve()
    if any(whole.glob("lib/python3*")) and not home.is_relative_to(whole):
        needed.append(f"(subpath {_quoted(whole)})")
    return needed


def with_own_temp(env: dict[str, str], folder: Path) -> dict[str, str]:
    """Programs that keep a cache or temporary files get a place where they may write."""
    names = ("TMPDIR", "MPLCONFIGDIR", "XDG_CACHE_HOME", "NUMBA_CACHE_DIR")
    return {**env, **dict.fromkeys(names, str(folder.resolve()))}


def _quoted(path: Path) -> str:
    # ``resolve``: the sandbox knows only real paths, and /var is a link.
    text = str(path.resolve()).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{text}"'


def working_packages(python: Path, names: list[str], env: dict[str, str]) -> list[str] | None:
    """Which packages really start. ``None`` if that cannot be found out safely.

    Nobody is asked for this, so it only ever starts a Python that the person installed for all
    projects. One that a project or a plan brings along could be any program.
    """
    if not has_sandbox() or not names or not _is_the_persons(python, env):
        return None
    with tempfile.TemporaryDirectory(prefix="agentos-probe-") as folder:
        try:
            done = subprocess.run(  # noqa: S603 - no shell, and only a Python of the person
                sandboxed([str(python), "-I", "-c", _PROBE, *names], [Path(folder)]),
                capture_output=True,
                text=True,
                timeout=PROBE_SECONDS,
                cwd=folder,
                env=with_own_temp(env, Path(folder)),
                check=False,
            )
            found = json.loads(done.stdout.strip().splitlines()[-1])
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            return None
    return [name for name in names if name in found]


def _is_the_persons(python: Path, env: dict[str, str]) -> bool:
    folders = {part.rstrip("/") for part in env.get("PATH", "").split(":") if part.startswith("/")}
    # The environment of a project is in the PATH too while it is active.
    own = (python.parent.parent / "pyvenv.cfg").exists() or python.is_relative_to(Path.cwd())
    return str(python.parent) in folders and not own


def _catches_import(handler: ast.ExceptHandler) -> bool:
    caught = ast.unparse(handler.type) if handler.type is not None else "Exception"
    return re.search(r"\b(?:ImportError|ModuleNotFoundError|Exception)\b", caught) is not None


def missing_imports(script: str, python: Path, own: set[str]) -> list[str]:
    """What a script imports and this Python cannot. Nothing of the script itself is run."""
    try:
        parsed = ast.parse(script)
    except (SyntaxError, ValueError):
        return []  # That is found and said elsewhere.
    names: dict[str, None] = {}
    optional = {
        id(inner)
        for node in ast.walk(parsed)
        if isinstance(node, ast.Try) and any(_catches_import(item) for item in node.handlers)
        for step in node.body
        for inner in ast.walk(step)
    }
    for node in ast.walk(parsed):
        if id(node) in optional:
            continue  # It goes on without it.
        if isinstance(node, ast.Import):
            names |= dict.fromkeys(item.name for item in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names[node.module] = None
    local = {PurePosixPath(name).stem for name in own} | {PurePosixPath(n).parts[0] for n in own}
    asked = [
        name
        for name in names
        if name.split(".")[0] not in sys.stdlib_module_names and name.split(".")[0] not in local
    ]
    env = SubprocessEnvSanitizer().sanitize(EnvProfile.VERIFICATION)
    works = working_packages(python, asked[:30], env)
    if works is None:
        # A Python that may not be started without a yes. Its folder shows what is not there.
        there = _installed(python)
        return [name for name in asked if there and name.split(".")[0] not in there]
    return [name for name in asked if name not in works]


def _installed(python: Path) -> set[str]:
    """The names that can be imported, as far as the folders of this Python show them."""
    places = [python.parent.parent]
    settings = places[0] / "pyvenv.cfg"
    with suppress(OSError, UnicodeDecodeError):
        if re.search(r"system-site-packages\s*=\s*true", settings.read_text("utf-8"), re.I):
            places.append(python.resolve().parent.parent)
    found = set()
    for place in places:
        for site in place.glob("lib/python3*/site-packages"):
            found |= {item.name.split(".")[0] for item in site.iterdir()}
            if any(item.suffix == ".pth" for item in site.iterdir()):
                return set()  # Packages can lie anywhere then.
    return found

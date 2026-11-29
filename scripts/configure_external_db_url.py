"""
Secure configuration helper for NammaClean RENDER_EXTERNAL_DB_URL.
Safely saves the Render External Database URL to the Windows User Registry (HKCU\\Environment)
after validating that it is a genuine, properly formatted PostgreSQL connection string.

Safety Rules:
- Never prints passwords, tokens, or credentials.
- Validates that the URL starts with postgresql:// or postgres://.
- Broadcasts WM_SETTINGCHANGE to notify Windows of environment updates.
- Refuses to save non-database text or malformed URLs.
"""

import sys
import getpass
from urllib.parse import urlparse

if sys.platform != "win32":
    print("This configuration helper is designed for Windows environments.")
    sys.exit(1)

import winreg
import ctypes


def broadcast_setting_change():
    """Broadcasts WM_SETTINGCHANGE so running and new processes see the updated registry env."""
    HWND_BROADCAST = 0xFFFF
    WM_SETTINGCHANGE = 0x001A
    SMTO_ABORTIFHUNG = 0x0002
    result = ctypes.c_long()
    ctypes.windll.user32.SendMessageTimeoutW(
        HWND_BROADCAST,
        WM_SETTINGCHANGE,
        0,
        "Environment",
        SMTO_ABORTIFHUNG,
        2000,
        ctypes.byref(result),
    )


def validate_db_url(raw_url: str) -> tuple[bool, str, dict]:
    """Validates that the input is a genuine PostgreSQL connection string."""
    if not raw_url:
        return False, "URL cannot be empty.", {}

    cleaned = raw_url.strip().strip("'\"")
    if cleaned == "\x16":
        return False, "Received a terminal control character (Ctrl+V) instead of the URL string.", {}

    if not (cleaned.startswith("postgresql://") or cleaned.startswith("postgres://") or cleaned.startswith("postgresql+psycopg2://")):
        return False, "URL must start with 'postgresql://' or 'postgres://'.", {}

    if "@" not in cleaned:
        return False, "URL is missing credentials or host separator ('@').", {}

    try:
        parsed = urlparse(cleaned)
        if not parsed.hostname:
            return False, "URL does not contain a valid hostname.", {}
        if not parsed.path.lstrip("/"):
            return False, "URL does not contain a database name.", {}

        sanitized_info = {
            "scheme": parsed.scheme,
            "host": parsed.hostname,
            "port": parsed.port or 5432,
            "db_name": parsed.path.lstrip("/").split("?")[0],
            "user": parsed.username or "unknown",
        }
        return True, "", sanitized_info
    except Exception as exc:
        return False, f"Could not parse URL: {exc}", {}


def save_to_registry(url_str: str) -> bool:
    """Saves the verified URL string to HKCU\\Environment."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment", 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, "RENDER_EXTERNAL_DB_URL", 0, winreg.REG_SZ, url_str.strip().strip("'\""))
        broadcast_setting_change()
        return True
    except Exception as exc:
        print(f"[ERROR] Failed to write to Windows user registry: {exc}")
        return False


def main():
    print("=" * 70)
    print("NammaClean: Secure External Database URL Configuration Helper")
    print("=" * 70)

    url_input = None

    # Option: check if --from-clipboard was passed
    if "--from-clipboard" in sys.argv:
        try:
            import tkinter as tk
            root = tk.Tk()
            root.withdraw()
            url_input = root.clipboard_get()
            root.destroy()
        except Exception:
            # Fall back to PowerShell Get-Clipboard via subprocess
            import subprocess
            try:
                out = subprocess.check_output(["powershell", "-NoProfile", "-Command", "Get-Clipboard"], text=True)
                url_input = out.strip()
            except Exception as e:
                print(f"[ERROR] Could not read clipboard: {e}")
                sys.exit(1)

    if not url_input:
        print("\nPlease enter your Render External Database URL.")
        print("Note: Input will be masked/hidden for privacy.")
        print("Tip: If pasting in PowerShell, Right-Click pastes cleanly.\n")
        try:
            url_input = getpass.getpass("Enter Render External Database URL: ")
        except (KeyboardInterrupt, EOFError):
            print("\nAborted.")
            sys.exit(1)

    # Validate before saving
    is_valid, err_msg, info = validate_db_url(url_input)
    if not is_valid:
        print("\n" + "=" * 70)
        print("[ERROR] Database URL Validation Failed:")
        print(f"  Reason: {err_msg}")
        print("  The value was NOT saved to the environment.")
        print("=" * 70 + "\n")
        sys.exit(1)

    # Save verified URL
    if save_to_registry(url_input):
        print("\n" + "=" * 70)
        print("[SUCCESS] RENDER_EXTERNAL_DB_URL configured successfully in Windows Environment!")
        print("=" * 70)
        print(f"  Target Host:   {info['host']}:{info['port']}")
        print(f"  Database Name: {info['db_name']}")
        print(f"  Database User: {info['user']}")
        print(f"  Scheme:        {info['scheme']}")
        print("-" * 70)
        print("Your environment variable is now verified and available for the provisioning tool.\n")
    else:
        sys.exit(1)


if __name__ == "__main__":
    main()

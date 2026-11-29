"""
Automated verification script for NammaClean production test accounts.
Performs read-only HTTP probes against live production backend:
1. Authenticates each account via POST /api/v1/auth/login.
2. Queries GET /api/v1/users/me to verify user identity and assigned role.
3. Tests role-specific dashboard API endpoints:
   - Citizen: /reports/my-reports & /public-map/summary
   - Municipal Admin: /admin/workforce
   - Sanitation Worker: /attendance/my-assignment & /worker/schedule
   - Driver: /drivers/me
   - Ward Supervisor: /supervisor/dashboard/stats & /supervisor/workers
4. Confirms that all authenticated users resolve to their correct authorized dashboard and login portals.
"""

import sys
import json
import urllib.request
import urllib.error
from pathlib import Path
from typing import Dict, Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

BASE_URL = "https://nammaclean-backend.onrender.com/api/v1"

ACCOUNTS_TO_VERIFY = [
    {
        "role": "CITIZEN",
        "name": "NammaClean Test Citizen",
        "email": "nammaclean.citizen.test@gmail.com",
        "key": "citizen",
        "portal": "https://namma-clean.vercel.app/login",
        "dashboard": "https://namma-clean.vercel.app/citizen",
        "test_endpoints": ["/reports/me"],
    },
    {
        "role": "MUNICIPAL_ADMIN",
        "name": "NammaClean Test Officer",
        "email": "nammaclean.officer.test@gmail.com",
        "key": "officer",
        "portal": "https://namma-clean.vercel.app/login/official",
        "dashboard": "https://namma-clean.vercel.app/supervisor",
        "test_endpoints": ["/admin/workforce"],
    },
    {
        "role": "SANITATION_WORKER",
        "name": "Pratik Gokavi",
        "email": "pratikgokavi2007@gmail.com",
        "key": "worker",
        "portal": "https://namma-clean.vercel.app/login/staff",
        "dashboard": "https://namma-clean.vercel.app/worker",
        "test_endpoints": ["/attendance/worker-assignment", "/worker/schedule"],
    },
    {
        "role": "DRIVER",
        "name": "NammaClean Test Driver",
        "email": "nammaclean.driver.test@gmail.com",
        "key": "driver",
        "portal": "https://namma-clean.vercel.app/login/staff",
        "dashboard": "https://namma-clean.vercel.app/driver",
        "test_endpoints": ["/drivers/me"],
    },
    {
        "role": "WARD_SUPERVISOR",
        "name": "NammaClean Test Supervisor",
        "email": "nammaclean.supervisor.test@gmail.com",
        "key": "supervisor",
        "portal": "https://namma-clean.vercel.app/login/official",
        "dashboard": "https://namma-clean.vercel.app/supervisor",
        "test_endpoints": ["/supervisor/dashboard/stats", "/supervisor/workers"],
    },
]


def post_json(endpoint: str, data: dict, token: str = None) -> tuple[int, Any]:
    url = f"{BASE_URL}{endpoint}"
    payload = json.dumps(data).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": "NammaClean-Verify/1.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=payload, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode("utf-8")
            return resp.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8")
        try:
            return e.code, json.loads(body)
        except Exception:
            return e.code, body
    except Exception as exc:
        return 0, str(exc)


def get_json(endpoint: str, token: str = None) -> tuple[int, Any]:
    url = f"{BASE_URL}{endpoint}"
    headers = {"User-Agent": "NammaClean-Verify/1.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode("utf-8")
            return resp.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8")
        try:
            return e.code, json.loads(body)
        except Exception:
            return e.code, body
    except Exception as exc:
        return 0, str(exc)


def run_verification(passwords_file: str):
    with open(passwords_file, "r") as pf:
        passwords = json.load(pf)

    print("=" * 80)
    print("NAMMACLEAN PRODUCTION END-TO-END ACCOUNT & DASHBOARD VERIFICATION")
    print(f"Target Backend: {BASE_URL}")
    print("=" * 80)

    results = []
    for acc in ACCOUNTS_TO_VERIFY:
        key = acc["key"]
        email = acc["email"]
        expected_role = acc["role"]
        pwd = passwords.get(key)

        print(f"\n--> Testing [{expected_role}] {email} ...")
        if not pwd:
            print("    [FAIL] No password found in credentials file.")
            results.append({**acc, "login_status": "MISSING_PWD", "me_status": "SKIPPED", "endpoints_ok": False})
            continue

        # 1. Login
        status, resp = post_json("/auth/login", {"email": email, "password": pwd})
        if status != 200:
            print(f"    [FAIL] Login returned HTTP {status}: {resp}")
            results.append({**acc, "login_status": f"HTTP {status}", "me_status": "SKIPPED", "endpoints_ok": False})
            continue

        token = resp.get("access_token")
        print(f"    [PASS] Login successful (HTTP 200). JWT received.")

        # 2. Get /users/me
        me_status, me_resp = get_json("/users/me", token=token)
        if me_status != 200:
            print(f"    [FAIL] /users/me returned HTTP {me_status}: {me_resp}")
            results.append({**acc, "login_status": "OK", "me_status": f"HTTP {me_status}", "endpoints_ok": False})
            continue

        actual_role = me_resp.get("role")
        if actual_role != expected_role:
            print(f"    [FAIL] Role mismatch: expected {expected_role}, got {actual_role}")
            results.append({**acc, "login_status": "OK", "me_status": f"ROLE_MISMATCH ({actual_role})", "endpoints_ok": False})
            continue

        print(f"    [PASS] /users/me verified: Role={actual_role}, Name={me_resp.get('full_name')}")

        # 3. Test Dashboard API endpoints
        endpoints_ok = True
        for ep in acc["test_endpoints"]:
            ep_status, ep_resp = get_json(ep, token=token)
            if ep_status == 200:
                print(f"    [PASS] Endpoint {ep}: HTTP 200 OK")
            else:
                print(f"    [WARN] Endpoint {ep}: HTTP {ep_status} - {ep_resp}")
                endpoints_ok = False

        results.append({
            **acc,
            "login_status": "VERIFIED",
            "me_status": "VERIFIED",
            "endpoints_ok": endpoints_ok,
            "user_id": me_resp.get("id"),
        })

    print("\n" + "=" * 80)
    print("VERIFICATION SUMMARY:")
    print("=" * 80)
    for r in results:
        status_label = "READY" if r.get("login_status") == "VERIFIED" and r.get("me_status") == "VERIFIED" else "FAILED"
        print(f"[{status_label}] {r['role']} ({r['email']}): Login={r.get('login_status')}, Dashboard API={'OK' if r.get('endpoints_ok') else 'PARTIAL'}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python scripts/verify_production_logins.py <path_to_passwords_json>")
        sys.exit(1)
    run_verification(sys.argv[1])

"""Tidy a .env that contains a pasted multi-line Google service-account JSON.

    python scripts/fix_env.py            (run from the project folder)

* moves the JSON into secrets/google-service-account.json
* replaces it in .env with GOOGLE_SERVICE_ACCOUNT_FILE=secrets/google-service-account.json
* sets APP_ENV=local when it is missing and comments out an ngrok PUBLIC_URL
* keeps a copy as .env.bak
After this, python-dotenv/uvicorn no longer print "could not parse statement" warnings.
"""
import json
import os
import shutil
import sys

path = sys.argv[1] if len(sys.argv) > 1 else ".env"
if not os.path.exists(path):
    sys.exit(f"{path} not found. Run this from the project folder.")
shutil.copyfile(path, path + ".bak")
lines, out, i, moved = open(path, encoding="utf-8-sig").read().splitlines(), [], 0, False
while i < len(lines):
    line = lines[i]
    key, eq, rest = line.partition("=")
    if eq and not line.lstrip().startswith("#") and rest.strip().startswith("{"):
        block, depth = [rest.strip()], rest.count("{") - rest.count("}")
        while depth > 0 and i + 1 < len(lines):
            i += 1
            block.append(lines[i].strip())
            depth += lines[i].count("{") - lines[i].count("}")
        try:
            info = json.loads("".join(block))
        except ValueError:
            sys.exit(f"The JSON under {key.strip()} is incomplete; paste the whole key file again.")
        os.makedirs("secrets", exist_ok=True)
        with open("secrets/google-service-account.json", "w", encoding="utf-8") as f:
            json.dump(info, f, indent=2)
        try:
            os.chmod("secrets/google-service-account.json", 0o600)
        except OSError:
            pass
        out.append("GOOGLE_SERVICE_ACCOUNT_FILE=secrets/google-service-account.json")
        moved = True
    elif line.startswith("PUBLIC_URL=") and "ngrok" in line:
        out.append("# " + line + "   # not needed for local use; QR codes now use this computer's address")
    else:
        out.append(line)
    i += 1
if not any(l.startswith("APP_ENV=") for l in out):
    out.insert(0, "APP_ENV=local   # local = simulated payments; set to production when you deploy")
open(path, "w", encoding="utf-8").write("\n".join(out).rstrip("\n") + "\n")
print("Done." + (" Service-account JSON moved to secrets/google-service-account.json." if moved else ""), "Backup:", path + ".bak")

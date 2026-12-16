"""Fresh app home with one Goa case (round-1 statements + 40 complaints) for the screen recording."""
import shutil, sys
from pathlib import Path
REPO = Path(sys.argv[1]); HOME = Path(sys.argv[2])
sys.path.insert(0, str(REPO))
import os
os.environ["TRACEHOLD_HOME"] = str(HOME)
shutil.rmtree(HOME, ignore_errors=True)
from tracehold import store
store.init(); store.ensure_users(store.DEMO_USERS)
user = store.verify_user("officer", store.DEMO_PASSWORD)
G = REPO / "examples" / "goa_candolim"
cid = store.create_case("Candolim banker-panel ring (Goa replica)", user, "Cyber Crime PS, North Goa")
for p in sorted((G / "statements" / "round1_first_requests").iterdir()):
    store.add_file(cid, "statement", p.name, p.read_bytes(), user)
for p in sorted((G / "complaints").glob("*.json")):
    store.add_file(cid, "complaint", p.name, p.read_bytes(), user)
print("case", cid, "ready in", HOME)

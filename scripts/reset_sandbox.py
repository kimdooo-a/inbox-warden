"""Reset the sandbox: empty mailbox folders, restore the seed calendar,
clear the kill switch, and put the demo mail in the inbox."""
import shutil
from pathlib import Path

root = Path(__file__).resolve().parents[1]
box = root / "sandbox" / "mailbox"
shutil.rmtree(box, ignore_errors=True)
for d in ("inbox", "processed", "newsletters", "needs-human", "quarantine", "outbox"):
    (box / d).mkdir(parents=True, exist_ok=True)
shutil.copy2(root / "sandbox" / "calendar.seed.ics", root / "sandbox" / "calendar.ics")
(root / "state" / "KILL").unlink(missing_ok=True)
for f in sorted((root / "sandbox" / "demo-mail").glob("*.eml")):
    shutil.copy2(f, box / "inbox" / f.name)
print(f"sandbox reset; {len(list((box / 'inbox').glob('*.eml')))} demo emails in the inbox")

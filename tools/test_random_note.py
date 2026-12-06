"""랜덤 단추 시험: 노트가 목록 아래쪽(첫 덩어리 밖)에 있어도 목록에서 선택되고 보이는지. py -3 -I -X utf8 tools/test_random_note.py"""
import json
import os
import random
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))
tmp = tempfile.mkdtemp(prefix="random-note-")
os.environ["APPDATA"] = os.path.join(tmp, "appdata")
vault = os.path.join(tmp, "vault")
os.makedirs(os.path.join(tmp, "appdata", "iamtalkernote"))
os.makedirs(vault)
json.dump({"root": vault}, open(os.path.join(tmp, "appdata", "iamtalkernote", "config.json"), "w"))
for i in range(350):
    with open(os.path.join(vault, f"노트{i:03d}.md"), "w", encoding="utf-8") as f:
        f.write(f"# 노트{i:03d}\n\n본문 {i}\n")

import notes  # noqa: E402

fails = 0


def check(name, ok):
    global fails
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails += 1


app = notes.App()
app.root.update()
app.reload_notes()
app.root.update()
random.seed(7)
for trial in range(3):
    app.open_random_note()
    app.root.update()
    cur = app.cur["path"]
    in_results = any(m["path"] == cur for m in app.results)
    drawn = any(m["path"] == cur for _a, _b, m in app.cards)
    idx = next(i for i, m in enumerate(app.results) if m["path"] == cur)
    check(f"trial {trial}: note is in the drawn cards (index {idx})", in_results and drawn)
    sel = [a for a, b, m in app.cards if m["path"] == cur]
    tagged = bool(sel) and "selcard" in app.lst.tag_names(f"{sel[0]}.0")
    check(f"trial {trial}: note is highlighted in the list", tagged)
    view = app.lst.bbox(f"{sel[0]}.0") if sel else None
    check(f"trial {trial}: note is scrolled into view", view is not None)
# ← → 단추: 본 순서(기록)대로 간다. 랜덤으로 여러 개 본 뒤 ←는 직전에 본 랜덤 노트
seq = []
for _ in range(3):
    app.open_random_note()
    app.root.update()
    seq.append(app.cur["path"])
app.step_note(-1)
app.root.update()
check("back: shows the previously viewed random note", app.cur["path"] == seq[1])
a = next(a for a, _b, m in app.cards if m["path"] == app.cur["path"])
check("back: highlighted in the list", "selcard" in app.lst.tag_names(f"{a}.0"))
app.step_note(-1)
app.root.update()
check("back twice: the first random note", app.cur["path"] == seq[0])
app.step_note(1)
app.root.update()
check("forward: the second random note", app.cur["path"] == seq[1])
check("← → buttons exist", hasattr(app, "prev_btn") and hasattr(app, "next_btn"))
# 노트북을 골라 두면 그 노트북과 하위 노트북에서만 고른다
for rel in ("업무/갑.md", "업무/하위/을.md", "업무함/병.md"):   # '업무함'은 이름이 '업무'로 시작하지만 다른 노트북
    os.makedirs(os.path.dirname(os.path.join(vault, rel)), exist_ok=True)
    with open(os.path.join(vault, rel), "w", encoding="utf-8") as f:
        f.write("본문")
os.makedirs(os.path.join(vault, "빈곳"))
app.nb = "업무"
app.reload_notes()
app.root.update()
seen = set()
for _ in range(20):
    app.open_random_note()
    app.root.update()
    seen.add(app.cur["title"])
check("notebook: only the notebook and its sub-notebooks", seen == {"갑", "을"})
check("notebook: the selection stays", app.nb == "업무")
app.nb = "빈곳"
app.close_note()
app.reload_notes()
app.root.update()
app.open_random_note()
app.root.update()
check("empty notebook: nothing opens", app.cur is None and app.nb == "빈곳")
app.nb = notes.ALL
app.reload_notes()
app.root.update()
seen = set()
for _ in range(10):
    app.open_random_note()
    app.root.update()
    seen.add(app.cur["nb"])
check("all notes: picks from everything", "" in seen and app.nb == notes.ALL)
app.root.destroy()
print("FAILS:", fails)
sys.exit(1 if fails else 0)

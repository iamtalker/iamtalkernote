"""노트를 끌어 노트북에 넣기와 노트북 이름 바꾸기를 실제 창으로 시험. 임시 APPDATA·임시 노트 폴더만 쓴다.
py -3 -X utf8 tools/test_nb_move_rename_app.py"""
import json
import os
import sys
import tempfile
import time
import types

tmp = tempfile.mkdtemp(prefix="nbmv-")
vault = os.path.join(tmp, "v")
for d in ("업무/하위", "보관"):
    os.makedirs(os.path.join(vault, *d.split("/")))
os.makedirs(os.path.join(tmp, "appdata", "iamtalkernote"))
with open(os.path.join(tmp, "appdata", "iamtalkernote", "config.json"), "w", encoding="utf-8") as f:
    f.write(json.dumps({"root": vault}))
for rel in ("업무/가.md", "업무/나.md", "업무/하위/다.md"):
    with open(os.path.join(vault, *rel.split("/")), "w", encoding="utf-8") as f:
        f.write("본문 " + rel)
os.environ["APPDATA"] = os.path.join(tmp, "appdata")
os.environ["IAT_NO_SINGLE"] = "1"
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
import notes  # noqa: E402
import savedsearch  # noqa: E402

fails = 0


def check(name, ok):
    global fails
    print(("  ✔ " if ok else "  ✘ ") + name)
    fails += 0 if ok else 1


a = notes.App()
a.root.geometry("1200x800+40+40")


def pump(n=30):
    for _ in range(n):
        a.root.update()
        time.sleep(0.02)


def path(rel):
    return os.path.join(vault, *rel.split("/"))


def note(title):
    return next(x for x in a.notes if x["title"] == title)


def row_of(key):
    return f"nb{a.nb_keys.index(key)}"


def point(widget, x, y, state=0):
    return types.SimpleNamespace(x=x, y=y, x_root=widget.winfo_rootx() + x, y_root=widget.winfo_rooty() + y, state=state)


def card_point(title, state=0):
    line = next(s for (s, (_, _, n)) in zip(a.card_starts, a.cards) if n["title"] == title)
    a.lst.see(f"{line}.0")
    pump(3)
    x, y, w, h = a.lst.bbox(f"{line}.0")
    return point(a.lst, x + 2, y + h // 2, state)


def tree_point(key):
    a.nbtree.see(row_of(key))
    pump(3)
    x, y, w, h = a.nbtree.bbox(row_of(key))
    return point(a.nbtree, x + 40, y + h // 2)


def drag(title, key):
    a.on_list_click(card_point(title))
    end = tree_point(key)
    a.on_list_drag(end)
    marked = a.nbtree.tag_has("drop")
    a.on_list_drop(end)
    pump(10)
    return marked


pump(60)
a.root.lift()
a.root.attributes("-topmost", True)
a.reload_notes()
pump(20)
a.toggle_favorite(note("다"))
a.docs.set_folder_tags("업무/하위", ["중요"])
a.docs.set_folder_memo("업무", "메모")
a.store.snapshot(path("업무/하위/다.md"), "새 글", 10, 0)

marked = drag("가", "보관")
check("놓을 노트북이 표시된다", bool(marked))
check("끌어 놓으면 노트가 옮겨진다", os.path.isfile(path("보관/가.md")) and not os.path.exists(path("업무/가.md")))
check("표시는 지워진다", not a.nbtree.tag_has("drop"))

start = card_point("나")
a.on_list_click(start)
a.on_list_drop(start)
check("그냥 누르면 옮기지 않는다", os.path.isfile(path("업무/나.md")))

a.pick_multi([note("가"), note("나")])
drag("나", "업무/하위")
check("여러 개를 골라 끌면 모두 옮겨진다", os.path.isfile(path("업무/하위/가.md")) and os.path.isfile(path("업무/하위/나.md")))

a.on_list_click(card_point("나"))
a.on_list_drag(tree_point(notes.ALL))
a.on_list_drop(tree_point(notes.ALL))
check("'모든 파일'에는 놓이지 않는다", os.path.isfile(path("업무/하위/나.md")))

savedsearch.simpledialog.askstring = lambda *x, **k: "회사"
a.rename_notebook("업무")
pump(20)
check("폴더 이름이 바뀐다", os.path.isfile(path("회사/하위/다.md")) and not os.path.exists(path("업무")))
check("즐겨찾기가 따라간다", a.fav.is_fav("회사/하위/다.md") and not a.fav.is_fav("업무/하위/다.md"))
check("폴더 태그·메모가 따라간다", a.docs.folder_tags() == {"회사/하위": ["중요"]} and a.docs.folder_memos() == {"회사": "메모"})
check("버전 기록이 따라간다", len(a.store.versions(path("회사/하위/다.md"))) >= 1)
check("목록에 새 이름이 보인다", "회사/하위" in a.nb_keys and "업무" not in a.nb_keys)

errors = []
savedsearch.messagebox.showerror = lambda *x, **k: errors.append(x)
savedsearch.simpledialog.askstring = lambda *x, **k: "보관"
a.rename_notebook("회사")
check("이미 있는 이름이면 합치지 않고 알린다", bool(errors) and os.path.isdir(path("회사")) and os.path.isdir(path("보관")))

a.root.destroy()
print("실패", fails)
sys.exit(1 if fails else 0)
